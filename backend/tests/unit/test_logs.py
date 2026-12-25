import json
import logging
import sys

from taskflow.observability.logs import JsonFormatter, log_context


def format_line(message: str, *args: object, **attributes: object) -> str:
    record = logging.makeLogRecord(
        {"name": "test", "levelname": "INFO", "msg": message, "args": args, **attributes}
    )
    return JsonFormatter().format(record)


def test_each_record_is_one_line_of_json() -> None:
    line = format_line('first\nsecond "%s"', "é", fields={"path": "/x\n/y", "when": object()})
    assert "\n" not in line
    entry = json.loads(line)
    assert entry["message"] == 'first\nsecond "é"'
    assert entry["level"] == "info"
    assert entry["path"] == "/x\n/y"


def test_context_nests_and_is_removed_afterwards() -> None:
    with log_context(worker_id="w1"):
        with log_context(job_id="j1", attempt=2):
            inner = json.loads(format_line("inner"))
        outer = json.loads(format_line("outer"))
    after = json.loads(format_line("after"))
    assert (inner["worker_id"], inner["job_id"], inner["attempt"]) == ("w1", "j1", 2)
    assert outer["worker_id"] == "w1"
    assert "job_id" not in outer
    assert "worker_id" not in after


def test_context_cannot_overwrite_the_standard_fields() -> None:
    with log_context(level="fake", message="fake"):
        entry = json.loads(format_line("real"))
    assert (entry["level"], entry["message"]) == ("info", "real")


def test_exceptions_include_a_traceback() -> None:
    try:
        raise ValueError("broken")
    except ValueError:
        entry = json.loads(format_line("oops", exc_info=sys.exc_info()))
    assert "ValueError: broken" in entry["traceback"]

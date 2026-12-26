import logging
from collections.abc import Callable, Mapping
from threading import Event

logger = logging.getLogger(__name__)


class Loop:
    """Runs its tasks in order whenever it is woken and, if given an interval, that often too.

    A task handles one batch and returns how many items it had, so it is repeated until that is 0.
    A task that fails is tried again on the next turn, and does not stop the others.
    """

    def __init__(
        self, tasks: Mapping[str, Callable[[], int]], *, interval: float | None = None
    ) -> None:
        self._tasks = tasks
        self._interval = interval
        self._wake = Event()
        self._stopping = False
        self._failures: dict[str, type[Exception]] = {}

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()

    def run(self) -> None:
        while True:
            self._wake.wait(self._interval)
            self._wake.clear()  # before the tasks, so a wake-up during them is not lost
            if self._stopping:
                return
            for name, task in self._tasks.items():
                self._run_task(name, task)

    def _run_task(self, name: str, task: Callable[[], int]) -> None:
        try:
            while not self._stopping and task():
                pass
        except Exception as error:  # whatever it is, the loop must live
            if type(error) is not self._failures.get(name):  # once per outage, not once per turn
                logger.warning("%s failed; it will be tried again", name, exc_info=True)
            self._failures[name] = type(error)
        else:
            if not self._stopping and name in self._failures:
                del self._failures[name]
                logger.info("%s works again", name)

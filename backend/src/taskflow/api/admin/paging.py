from collections.abc import Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, Field

Limit = Annotated[int, Query(ge=1, le=200)]


class Page[T](BaseModel):
    items: list[T]
    next_cursor: UUID | None = Field(description="Pass as cursor to get the next, older page")


def to_page[T: BaseModel](model: type[T], found: Sequence[Any], limit: int) -> Page[T]:
    """Ask the service for one row more than the limit: it shows whether there is another page."""
    items = [model.model_validate(row) for row in found[:limit]]
    return Page(items=items, next_cursor=found[limit - 1].id if len(found) > limit else None)

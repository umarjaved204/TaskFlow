from uuid import UUID

from sqlalchemy import Select
from sqlalchemy.orm import InstrumentedAttribute


def newest_first[*Ts](
    query: Select[*Ts], row_id: InstrumentedAttribute[UUID], before: UUID | None, limit: int | None
) -> Select[*Ts]:
    """IDs sort by creation time, so "before" is a position that stays put."""
    query = query.order_by(row_id.desc()).limit(limit)
    return query if before is None else query.where(row_id < before)

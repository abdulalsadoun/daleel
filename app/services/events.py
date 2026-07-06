"""emit() is the single funnel for "something happened":
writes an Event row (the Logs tab) and fans out to notify instances
(Discord etc). Both consumers see the same message.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Event
from .notifier import notify_all


async def emit(
    session: AsyncSession,
    kind: str,
    level: str,
    message: str,
    details: list[dict] | None = None,
    notify: bool = True,
) -> None:
    session.add(Event(kind=kind, level=level, message=message, details=details or []))
    await session.commit()
    if notify:
        await notify_all(session, message, level)

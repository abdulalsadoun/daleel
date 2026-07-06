"""Streaming operations + activity log.

The stream endpoints run the same orchestrator functions as their
blocking counterparts, but yield NDJSON progress lines as each
per-instance step starts/finishes, ending with a `done` (or `error`)
line. The UI renders these as a live task list.

Line shapes:
  {"type":"step","instance":"pihole-main","kind":"cname","status":"running|ok|fail","detail":"..."}
  {"type":"done", ...operation-specific summary...}
  {"type":"error","detail":"..."}
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import require_auth
from ..db import get_session
from ..models import Event
from ..schemas import ServiceIn
from ..services import orchestrator

router = APIRouter(prefix="/api", tags=["stream", "events"], dependencies=[Depends(require_auth)])

_SENTINEL = object()


def _ndjson_runner(coro_factory):
    """Bridge an orchestrator call (with on_step callback) into an NDJSON stream."""
    queue: asyncio.Queue = asyncio.Queue()

    async def on_step(ev: dict) -> None:
        await queue.put({"type": "step", **ev})

    async def runner() -> None:
        try:
            summary = await coro_factory(on_step)
            await queue.put({"type": "done", **summary})
        except orchestrator.OrchestratorError as exc:
            await queue.put({"type": "error", "detail": str(exc)})
        except Exception as exc:  # never leave the stream hanging
            await queue.put({"type": "error", "detail": f"Unexpected error: {exc}"})
        await queue.put(_SENTINEL)

    async def gen():
        task = asyncio.create_task(runner())
        while True:
            item = await queue.get()
            if item is _SENTINEL:
                break
            yield json.dumps(item) + "\n"
        await task

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@router.post("/services/stream")
async def publish_stream(body: ServiceIn, session: AsyncSession = Depends(get_session)):
    async def run(on_step):
        result = await orchestrator.publish_service(
            session,
            name=body.name,
            domain=body.domain,
            forward_ip=body.forward_ip,
            forward_port=body.forward_port,
            forward_scheme=body.forward_scheme,
            target_id=body.target_id,
            on_step=on_step,
        )
        return {
            "fully_synced": result.fully_synced,
            "dns_results": result.dns_results,
            "service_id": result.service.id,
        }

    return _ndjson_runner(run)


@router.post("/services/{service_id}/unpublish-stream")
async def unpublish_stream(service_id: int, session: AsyncSession = Depends(get_session)):
    async def run(on_step):
        ok = await orchestrator.unpublish_service(session, service_id, on_step=on_step)
        return {"ok": ok}

    return _ndjson_runner(run)


@router.get("/events")
async def list_events(limit: int = 100, session: AsyncSession = Depends(get_session)) -> list[dict]:
    rows = (
        await session.scalars(select(Event).order_by(Event.id.desc()).limit(min(limit, 500)))
    ).all()
    return [
        {
            "id": e.id,
            "kind": e.kind,
            "level": e.level,
            "message": e.message,
            "details": e.details,
            "created_at": e.created_at.isoformat(),
        }
        for e in rows
    ]

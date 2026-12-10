"""Endpoints for OpenAvatarChat workers only (private network + shared token).
The reverse proxy does not route /internal/* to the public internet."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import TranscriptMessage
from ..schemas import InternalMessageIn, InternalMetricIn
from ..security import get_db, internal_caller

router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(internal_caller)],
                   include_in_schema=False)


@router.get("/oac-sessions/{webrtc_id}")
async def session_config(webrtc_id: str, request: Request, db: AsyncSession = Depends(get_db)):
    svc = request.app.state.sessions
    conn, s = await svc.resolve_connection(db, webrtc_id)
    if conn is None or s is None:
        raise HTTPException(404, "unknown session")
    return {"app_session_id": s.id, "system_prompt": s.system_prompt,
            "history": await svc.history(db, s.id)}


@router.post("/oac-sessions/{webrtc_id}/messages", status_code=204)
async def add_message(webrtc_id: str, body: InternalMessageIn, request: Request, db: AsyncSession = Depends(get_db)):
    conn, s = await request.app.state.sessions.resolve_connection(db, webrtc_id)
    if s is None:
        raise HTTPException(404, "unknown session")
    if not body.text and not body.interrupted:
        return
    db.add(TranscriptMessage(session_id=s.id, role=body.role, text=body.text, interrupted=body.interrupted))
    await db.commit()


@router.post("/oac-sessions/{webrtc_id}/metrics", status_code=204)
async def add_metric(webrtc_id: str, body: InternalMetricIn, request: Request, db: AsyncSession = Depends(get_db)):
    svc = request.app.state.sessions
    conn, s = await svc.resolve_connection(db, webrtc_id)
    source = conn.worker_id if conn is not None else body.source
    await svc.record_metric(db, s.id if s else None, source, body.name, body.value_ms, body.data)

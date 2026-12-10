from typing import List

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ConversationSession, TranscriptMessage, User
from ..rate_limit import limit
from ..schemas import (ClientMetricIn, ConnectedIn, EndIn, IceCandidateIn, OfferIn, OfferOut,
                       SessionCreateIn, SessionOut, TranscriptItem)
from ..security import current_user, get_db
from ..services.ice import ice_servers_for

router = APIRouter(prefix="/api", tags=["sessions"])
# keyed by client IP (route dependencies run before authentication is resolved)
signalling_limit = Depends(limit("signalling", "rate_limit_signalling_per_min"))


def svc(request: Request):
    return request.app.state.sessions


async def _out(request, db, s: ConversationSession, alerts=None) -> SessionOut:
    return SessionOut(
        id=s.id, status=s.status, queue_position=await svc(request).queue_position(db, s),
        created_at=s.created_at, started_at=s.started_at, ended_at=s.ended_at, end_reason=s.end_reason,
        max_duration_s=request.app.state.settings.session_max_duration_s, alerts=alerts or [],
    )


@router.get("/rtc/ice-servers")
async def ice_servers(request: Request, user: User = Depends(current_user)):
    return ice_servers_for(request.app.state.settings, user.id)


@router.post("/sessions", response_model=SessionOut, status_code=201)
async def create_session(body: SessionCreateIn, request: Request, user: User = Depends(current_user),
                         db: AsyncSession = Depends(get_db)):
    request.app.state.rate_limiter.check("session_create", user.id,
                                         request.app.state.settings.rate_limit_session_create_per_min)
    s = await svc(request).create(db, user.id, body.system_prompt, body.replace_existing)
    return await _out(request, db, s)


@router.get("/sessions", response_model=List[SessionOut])
async def list_sessions(request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(ConversationSession).where(ConversationSession.user_id == user.id)
                             .order_by(ConversationSession.created_at.desc()).limit(50))).scalars().all()
    return [await _out(request, db, s) for s in rows]


@router.get("/sessions/{session_id}", response_model=SessionOut, dependencies=[signalling_limit])
async def get_session(session_id: str, request: Request, user: User = Depends(current_user),
                      db: AsyncSession = Depends(get_db)):
    s, alerts = await svc(request).heartbeat(db, user.id, session_id)
    return await _out(request, db, s, alerts)


@router.post("/sessions/{session_id}/heartbeat", response_model=SessionOut, dependencies=[signalling_limit])
async def heartbeat(session_id: str, request: Request, user: User = Depends(current_user),
                    db: AsyncSession = Depends(get_db)):
    s, alerts = await svc(request).heartbeat(db, user.id, session_id)
    return await _out(request, db, s, alerts)


@router.post("/sessions/{session_id}/webrtc/offer", response_model=OfferOut, dependencies=[signalling_limit])
async def webrtc_offer(session_id: str, body: OfferIn, request: Request, user: User = Depends(current_user),
                       db: AsyncSession = Depends(get_db)):
    return await svc(request).offer(db, user.id, session_id, body.sdp, body.type)


@router.post("/sessions/{session_id}/webrtc/ice", dependencies=[signalling_limit])
async def webrtc_ice(session_id: str, body: IceCandidateIn, request: Request, user: User = Depends(current_user),
                     db: AsyncSession = Depends(get_db)):
    ok = await svc(request).ice_candidate(db, user.id, session_id, body.connection_id, body.candidate)
    return {"status": "success" if ok else "ignored"}


@router.post("/sessions/{session_id}/connected", response_model=SessionOut, dependencies=[signalling_limit])
async def connected(session_id: str, body: ConnectedIn, request: Request, user: User = Depends(current_user),
                    db: AsyncSession = Depends(get_db)):
    s = await svc(request).mark_connected(db, user.id, session_id, body.connection_id)
    return await _out(request, db, s)


@router.post("/sessions/{session_id}/end", response_model=SessionOut)
async def end_session(session_id: str, body: EndIn, request: Request, user: User = Depends(current_user),
                      db: AsyncSession = Depends(get_db)):
    s = await svc(request).end(db, user.id, session_id, body.reason)
    return await _out(request, db, s)


@router.post("/sessions/{session_id}/metrics", status_code=204, dependencies=[signalling_limit])
async def client_metric(session_id: str, body: ClientMetricIn, request: Request, user: User = Depends(current_user),
                        db: AsyncSession = Depends(get_db)):
    s = await svc(request)._owned(db, user.id, session_id)
    data = {k: v for k, v in (body.data or {}).items() if isinstance(v, (int, float, str, bool))} or None
    await svc(request).record_metric(db, s.id, "client", body.name, body.value_ms, data)


@router.get("/sessions/{session_id}/transcript", response_model=List[TranscriptItem])
async def transcript(session_id: str, request: Request, user: User = Depends(current_user),
                     db: AsyncSession = Depends(get_db)):
    s = await svc(request)._owned(db, user.id, session_id)
    rows = (await db.execute(select(TranscriptMessage).where(TranscriptMessage.session_id == s.id)
                             .order_by(TranscriptMessage.id))).scalars().all()
    return [TranscriptItem(role=m.role, text=m.text, interrupted=m.interrupted, created_at=m.created_at)
            for m in rows]

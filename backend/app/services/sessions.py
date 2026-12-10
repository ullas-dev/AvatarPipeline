"""Conversation session lifecycle, ownership, capacity and cleanup."""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..db import utcnow
from ..models import ConversationSession, MetricEvent, OacConnection, SessionStatus, TranscriptMessage
from .workers import WorkerError, WorkerPool

log = logging.getLogger("app.sessions")

ALERT_METRICS = ("llm_error", "tts_error", "asr_error")


class SessionError(Exception):
    def __init__(self, code: str, message: str, http_status: int, extra: Optional[Dict] = None):
        super().__init__(message)
        self.code, self.message, self.http_status, self.extra = code, message, http_status, extra or {}


class SessionService:
    def __init__(self, settings: Settings, sessionmaker: async_sessionmaker, pool: WorkerPool):
        self.settings = settings
        self.sessionmaker = sessionmaker
        self.pool = pool
        self._assign_lock = asyncio.Lock()

    # ------------------------------------------------------------------ queries
    async def _owned(self, db: AsyncSession, user_id: str, session_id: str) -> ConversationSession:
        s = await db.get(ConversationSession, session_id)
        # 404 (not 403) so the existence of other users' sessions is not revealed
        if s is None or s.user_id != user_id:
            raise SessionError("NOT_FOUND", "Session not found", 404)
        return s

    async def live_session_of(self, db: AsyncSession, user_id: str) -> Optional[ConversationSession]:
        q = select(ConversationSession).where(ConversationSession.user_id == user_id,
                                              ConversationSession.status.in_(SessionStatus.LIVE))
        return (await db.execute(q.order_by(ConversationSession.created_at.desc()))).scalars().first()

    async def worker_usage(self, db: AsyncSession) -> Dict[str, int]:
        q = (select(ConversationSession.worker_id, func.count())
             .where(ConversationSession.status.in_(SessionStatus.HOLDS_WORKER))
             .group_by(ConversationSession.worker_id))
        return {wid: n for wid, n in (await db.execute(q)).all() if wid}

    async def queue_position(self, db: AsyncSession, s: ConversationSession) -> Optional[int]:
        if s.status != SessionStatus.QUEUED:
            return None
        q = select(func.count()).where(ConversationSession.status == SessionStatus.QUEUED,
                                       ConversationSession.created_at < s.created_at)
        return int((await db.execute(q)).scalar_one()) + 1

    # ------------------------------------------------------------------ lifecycle
    async def create(self, db: AsyncSession, user_id: str, system_prompt: Optional[str],
                     replace: bool) -> ConversationSession:
        existing = await self.live_session_of(db, user_id)
        if existing is not None:
            if not replace:
                raise SessionError("DUPLICATE_SESSION",
                                   "You already have an active conversation (open in another tab?)",
                                   409, {"session_id": existing.id})
            await self._end(db, existing, "replaced")
        if system_prompt and len(system_prompt) > self.settings.max_system_prompt_chars:
            raise SessionError("INVALID", "System instructions are too long", 422)
        s = ConversationSession(user_id=user_id, status=SessionStatus.QUEUED,
                                system_prompt=(system_prompt or None))
        db.add(s)
        await db.commit()
        await self.assign_waiting()
        await db.refresh(s)
        return s

    async def assign_waiting(self):
        """Give free worker slots to queued sessions in FIFO order."""
        async with self._assign_lock:
            async with self.sessionmaker() as db:
                usage = await self.worker_usage(db)
                in_use = sum(usage.values())
                queued = (await db.execute(
                    select(ConversationSession).where(ConversationSession.status == SessionStatus.QUEUED)
                    .order_by(ConversationSession.created_at))).scalars().all()
                for s in queued:
                    if in_use >= self.settings.max_concurrent_sessions:
                        break
                    worker = self.pool.pick(usage)
                    if worker is None:
                        break
                    s.status, s.worker_id, s.assigned_at = SessionStatus.READY, worker.id, utcnow()
                    s.last_seen_at = utcnow()
                    usage[worker.id] = usage.get(worker.id, 0) + 1
                    in_use += 1
                    log.info("session %s assigned to %s", s.id, worker.id)
                await db.commit()

    async def heartbeat(self, db: AsyncSession, user_id: str, session_id: str) -> Tuple[ConversationSession, List[Dict]]:
        s = await self._owned(db, user_id, session_id)
        if s.status in SessionStatus.LIVE:
            s.last_seen_at = utcnow()
        alerts = []
        q = (select(MetricEvent).where(MetricEvent.session_id == s.id, MetricEvent.id > s.last_alert_id,
                                       MetricEvent.name.in_(ALERT_METRICS)).order_by(MetricEvent.id))
        for ev in (await db.execute(q)).scalars().all():
            alerts.append({"type": ev.name, "message": _alert_text(ev.name), "at": ev.created_at.isoformat()})
            s.last_alert_id = ev.id
        await db.commit()
        if s.status == SessionStatus.QUEUED:
            await self.assign_waiting()
            await db.refresh(s)
        return s, alerts

    async def offer(self, db: AsyncSession, user_id: str, session_id: str, sdp: str, sdp_type: str) -> Dict[str, str]:
        s = await self._owned(db, user_id, session_id)
        if s.status not in SessionStatus.HOLDS_WORKER:
            if s.status == SessionStatus.QUEUED:
                raise SessionError("QUEUED", "Waiting for a free avatar; please wait", 409)
            raise SessionError("SESSION_ENDED", "This conversation has ended", 410)
        worker = self.pool.get(s.worker_id)
        if worker is None:
            raise SessionError("WORKER_UNAVAILABLE", "Assigned avatar worker no longer exists", 503)
        webrtc_id = secrets.token_hex(16)
        db.add(OacConnection(webrtc_id=webrtc_id, session_id=s.id, worker_id=worker.id))
        s.last_seen_at = utcnow()
        await db.commit()   # the worker may call back for this id while the offer is in flight
        try:
            answer = await self.pool.send_offer(worker, sdp, sdp_type, webrtc_id)
        except WorkerError as e:
            await self.record_metric(db, s.id, "client", "signalling_error", None, {"code": e.code})
            raise SessionError(e.code, e.message, e.http_status) from e
        if s.status == SessionStatus.READY:
            s.status = SessionStatus.CONNECTING
        await db.commit()
        return {**answer, "connection_id": webrtc_id}

    async def ice_candidate(self, db: AsyncSession, user_id: str, session_id: str,
                            connection_id: str, candidate: Dict[str, Any]) -> bool:
        s = await self._owned(db, user_id, session_id)
        conn = await db.get(OacConnection, connection_id)
        if conn is None or conn.session_id != s.id or s.status not in SessionStatus.HOLDS_WORKER:
            raise SessionError("NOT_FOUND", "Connection not found", 404)
        worker = self.pool.get(conn.worker_id)
        if worker is None:
            raise SessionError("WORKER_UNAVAILABLE", "Avatar worker unavailable", 503)
        try:
            return await self.pool.send_ice_candidate(worker, connection_id, candidate)
        except WorkerError as e:
            raise SessionError(e.code, e.message, e.http_status) from e

    async def mark_connected(self, db: AsyncSession, user_id: str, session_id: str, connection_id: str):
        s = await self._owned(db, user_id, session_id)
        conn = await db.get(OacConnection, connection_id)
        if conn is None or conn.session_id != s.id:
            raise SessionError("NOT_FOUND", "Connection not found", 404)
        if s.status not in SessionStatus.HOLDS_WORKER:
            raise SessionError("SESSION_ENDED", "This conversation has ended", 410)
        now = utcnow()
        conn.connected_at = conn.connected_at or now
        s.status = SessionStatus.ACTIVE
        s.started_at = s.started_at or now
        s.last_seen_at = now
        await db.commit()
        return s

    async def end(self, db: AsyncSession, user_id: str, session_id: str, reason: str) -> ConversationSession:
        s = await self._owned(db, user_id, session_id)
        if s.status in SessionStatus.LIVE:
            await self._end(db, s, reason)
            await self.assign_waiting()
        return s

    async def _end(self, db: AsyncSession, s: ConversationSession, reason: str, failed: bool = False):
        s.status = SessionStatus.FAILED if failed else SessionStatus.ENDED
        s.ended_at, s.end_reason = utcnow(), reason[:64]
        await db.commit()
        log.info("session %s ended: %s", s.id, reason)

    # ------------------------------------------------------------------ internal (worker callbacks)
    async def resolve_connection(self, db: AsyncSession, webrtc_id: str):
        conn = await db.get(OacConnection, webrtc_id)
        if conn is None:
            return None, None
        return conn, await db.get(ConversationSession, conn.session_id)

    async def history(self, db: AsyncSession, session_id: str, limit: int = 40) -> List[Dict]:
        q = (select(TranscriptMessage).where(TranscriptMessage.session_id == session_id)
             .order_by(TranscriptMessage.id.desc()).limit(limit))
        rows = list(reversed((await db.execute(q)).scalars().all()))
        return [{"role": m.role, "text": m.text, "interrupted": m.interrupted} for m in rows]

    async def record_metric(self, db: AsyncSession, session_id: Optional[str], source: str, name: str,
                            value_ms: Optional[float], data: Optional[Dict]):
        db.add(MetricEvent(session_id=session_id, source=source[:64], name=name[:64],
                           value_ms=value_ms, data=data or None))
        await db.commit()

    # ------------------------------------------------------------------ cleanup
    async def cleanup(self) -> Dict[str, int]:
        st = self.settings
        now = utcnow()
        ended: Dict[str, int] = {}
        rules = [
            (SessionStatus.LIVE, "last_seen_at", st.heartbeat_timeout_s, "heartbeat_timeout"),
            ((SessionStatus.QUEUED,), "last_seen_at", st.queue_abandon_timeout_s, "queue_abandoned"),
            ((SessionStatus.READY, SessionStatus.CONNECTING), "assigned_at", st.connect_timeout_s, "connect_timeout"),
            ((SessionStatus.ACTIVE,), "started_at", st.session_max_duration_s, "max_duration"),
        ]
        async with self.sessionmaker() as db:
            for statuses, column, timeout, reason in rules:
                col = getattr(ConversationSession, column)
                res = await db.execute(
                    update(ConversationSession)
                    .where(ConversationSession.status.in_(statuses), col.is_not(None),
                           col < now - timedelta(seconds=timeout))
                    .values(status=SessionStatus.ENDED, ended_at=now, end_reason=reason)
                    .execution_options(synchronize_session=False))
                if res.rowcount:
                    ended[reason] = res.rowcount
            await db.commit()
        if ended:
            log.info("cleanup ended sessions: %s", ended)
        await self.assign_waiting()
        return ended


def _alert_text(name: str) -> str:
    return {
        "llm_error": "The AI model could not answer that turn (provider error). Please try again.",
        "tts_error": "Voice generation failed for part of the answer.",
        "asr_error": "Speech recognition failed for your last sentence. Please repeat it.",
    }.get(name, name)

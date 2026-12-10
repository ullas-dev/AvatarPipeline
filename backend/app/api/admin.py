"""Monitoring for administrators: workers, sessions, latency percentiles, GPU."""
from datetime import timedelta
from statistics import quantiles

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import utcnow
from ..models import ConversationSession, MetricEvent, SessionStatus
from ..security import admin_user, get_db

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(admin_user)])

LATENCY_METRICS = ["webrtc_connect", "first_video_frame", "response_latency", "interrupt_latency",
                   "asr", "llm_first_token", "llm_total", "tts_first_audio", "tts_segment", "video_fps",
                   "av_sync_estimate"]


def _pct(values, p):
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 1)
    return round(quantiles(values, n=100, method="inclusive")[p - 1], 1)


@router.get("/overview")
async def overview(request: Request, hours: int = Query(24, ge=1, le=24 * 30), db: AsyncSession = Depends(get_db)):
    svc, pool = request.app.state.sessions, request.app.state.workers
    usage = await svc.worker_usage(db)
    since = utcnow() - timedelta(hours=hours)

    workers = []
    for w in pool.workers.values():
        gpu = (await db.execute(select(MetricEvent).where(MetricEvent.name == "gpu", MetricEvent.source == w.id)
                                .order_by(MetricEvent.id.desc()).limit(1))).scalars().first()
        workers.append({"id": w.id, "healthy": w.healthy, "last_error": w.last_error,
                        "capacity": w.spec.capacity, "in_use": usage.get(w.id, 0),
                        "gpu": gpu.data if gpu else None,
                        "gpu_sampled_at": gpu.created_at.isoformat() if gpu else None})

    counts = dict((await db.execute(select(ConversationSession.status, func.count())
                                    .group_by(ConversationSession.status))).all())

    latency = {}
    for name in LATENCY_METRICS:
        vals = [v for (v,) in (await db.execute(
            select(MetricEvent.value_ms).where(MetricEvent.name == name, MetricEvent.value_ms.is_not(None),
                                               MetricEvent.created_at >= since)
            .order_by(MetricEvent.id.desc()).limit(2000))).all()]
        latency[name] = {"count": len(vals), "p50": _pct(vals, 50), "p95": _pct(vals, 95),
                         "max": round(max(vals), 1) if vals else None}

    errors = dict((await db.execute(
        select(MetricEvent.name, func.count()).where(MetricEvent.name.like("%error%"),
                                                     MetricEvent.created_at >= since)
        .group_by(MetricEvent.name))).all())

    return {
        "workers": workers,
        "capacity": {"max_concurrent_sessions": request.app.state.settings.max_concurrent_sessions,
                     "worker_slots": pool.total_capacity(),
                     "in_use": sum(usage.values())},
        "sessions_by_status": counts,
        "live_sessions": sum(counts.get(s, 0) for s in SessionStatus.LIVE),
        "latency_ms": latency,
        "errors": errors,
        "window_hours": hours,
    }


@router.get("/sessions")
async def recent_sessions(db: AsyncSession = Depends(get_db), limit: int = Query(50, ge=1, le=500)):
    rows = (await db.execute(select(ConversationSession).order_by(ConversationSession.created_at.desc())
                             .limit(limit))).scalars().all()
    return [{"id": s.id, "user_id": s.user_id, "status": s.status, "worker_id": s.worker_id,
             "created_at": s.created_at, "started_at": s.started_at, "ended_at": s.ended_at,
             "end_reason": s.end_reason} for s in rows]

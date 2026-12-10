from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, utcnow


def new_id() -> str:
    return uuid.uuid4().hex


class SessionStatus:
    QUEUED = "queued"          # waiting for a free avatar worker
    READY = "ready"            # worker reserved, browser may start WebRTC
    CONNECTING = "connecting"  # offer forwarded, waiting for media
    ACTIVE = "active"          # browser reported a connected peer connection
    ENDED = "ended"
    FAILED = "failed"

    LIVE = (QUEUED, READY, CONNECTING, ACTIVE)
    HOLDS_WORKER = (READY, CONNECTING, ACTIVE)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ConversationSession(Base):
    __tablename__ = "conversation_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True, default=SessionStatus.QUEUED)
    worker_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    system_prompt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    assigned_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    end_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_alert_id: Mapped[int] = mapped_column(Integer, default=0)   # last metric id reported to client


class OacConnection(Base):
    """One WebRTC connection (= one OpenAvatarChat session) of an app session.
    A reconnect creates a new row; the app session and its transcript persist."""
    __tablename__ = "oac_connections"
    webrtc_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), ForeignKey("conversation_sessions.id"), index=True)
    worker_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    connected_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class TranscriptMessage(Base):
    __tablename__ = "transcript_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(32), ForeignKey("conversation_sessions.id"))
    role: Mapped[str] = mapped_column(String(16))       # user | assistant
    text: Mapped[str] = mapped_column(Text)
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_transcript_session_id_id", "session_id", "id"),)


class MetricEvent(Base):
    __tablename__ = "metric_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(64))     # worker id | client
    name: Mapped[str] = mapped_column(String(64), index=True)
    value_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

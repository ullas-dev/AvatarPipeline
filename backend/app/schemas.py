from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, EmailStr, Field


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=100)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: str
    email: str
    display_name: str
    is_admin: bool


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class SessionCreateIn(BaseModel):
    system_prompt: Optional[str] = Field(default=None, max_length=4000)
    replace_existing: bool = False


class SessionOut(BaseModel):
    id: str
    status: str
    queue_position: Optional[int] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    end_reason: Optional[str] = None
    max_duration_s: int
    alerts: List[Dict[str, Any]] = []


class OfferIn(BaseModel):
    sdp: str = Field(min_length=10, max_length=200_000)
    type: Literal["offer"]


class OfferOut(BaseModel):
    sdp: str
    type: str
    connection_id: str


class IceCandidateIn(BaseModel):
    connection_id: str = Field(min_length=8, max_length=64)
    candidate: Dict[str, Any]


class ConnectedIn(BaseModel):
    connection_id: str = Field(min_length=8, max_length=64)


class EndIn(BaseModel):
    reason: str = Field(default="user_ended", max_length=64)


CLIENT_METRICS = Literal[
    "webrtc_connect", "first_video_frame", "response_latency", "interrupt_latency",
    "video_fps", "av_sync_estimate", "reconnect", "client_error",
]


class ClientMetricIn(BaseModel):
    name: CLIENT_METRICS
    value_ms: Optional[float] = Field(default=None, ge=0, le=3_600_000)
    data: Optional[Dict[str, Any]] = None


class TranscriptItem(BaseModel):
    role: str
    text: str
    interrupted: bool
    created_at: datetime


# ---- internal (worker -> backend) ----
class InternalMessageIn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=20_000)
    interrupted: bool = False


class InternalMetricIn(BaseModel):
    name: str = Field(max_length=64)
    value_ms: Optional[float] = None
    data: Optional[Dict[str, Any]] = None
    source: str = Field(default="worker", max_length=64)

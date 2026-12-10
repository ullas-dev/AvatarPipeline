from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSpec:
    """One OpenAvatarChat worker process: ``id=url`` or ``id=url|capacity``."""

    def __init__(self, worker_id: str, url: str, capacity: int = 1):
        self.id, self.url, self.capacity = worker_id, url.rstrip("/"), capacity

    @classmethod
    def parse_list(cls, raw: str) -> List["WorkerSpec"]:
        specs = []
        for i, item in enumerate(x.strip() for x in raw.split(",") if x.strip()):
            wid, _, rest = item.partition("=") if "=" in item else (f"worker-{i + 1}", "", item)
            url, _, cap = rest.partition("|")
            specs.append(cls(wid.strip(), url.strip(), int(cap) if cap else 1))
        ids = [s.id for s in specs]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate worker ids in OAC_WORKERS")
        return specs


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_secret_key: str = Field(default="dev-insecure-change-me", min_length=16)
    access_token_ttl_minutes: int = 12 * 60
    allow_registration: bool = True
    admin_emails: str = ""                       # comma separated; these accounts get the monitoring page

    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    frontend_origins: str = "http://localhost:5173"

    # OpenAvatarChat workers (private network). Example:
    #   OAC_WORKERS=worker-1=https://127.0.0.1:8282,worker-2=https://127.0.0.1:8283
    oac_workers: str = "worker-1=https://127.0.0.1:8282"
    oac_verify_tls: bool = False                 # workers use self-signed certs on the private network
    oac_request_timeout_s: float = 15.0
    app_internal_token: str = Field(default="dev-internal-token-change-me", min_length=16)

    max_concurrent_sessions: int = 1
    session_max_duration_s: int = 1800
    heartbeat_timeout_s: int = 45
    queue_abandon_timeout_s: int = 30
    connect_timeout_s: int = 90                  # assigned slot must be connected within this time
    cleanup_interval_s: int = 10
    worker_health_interval_s: int = 15
    max_system_prompt_chars: int = 2000

    # ICE servers handed to the browser
    stun_urls: str = "stun:stun.l.google.com:19302"
    turn_urls: str = ""                          # e.g. turn:turn.example.com:3478?transport=udp,turns:turn.example.com:5349
    turn_shared_secret: str = ""                 # coturn static-auth-secret (time-limited credentials)
    turn_username: str = ""                      # or static credentials
    turn_credential: str = ""
    turn_credential_ttl_s: int = 3600

    rate_limit_auth_per_min: int = 10
    rate_limit_session_create_per_min: int = 6
    rate_limit_signalling_per_min: int = 240

    @property
    def workers(self) -> List[WorkerSpec]:
        return WorkerSpec.parse_list(self.oac_workers)

    @property
    def origins(self) -> List[str]:
        return [o.strip() for o in self.frontend_origins.split(",") if o.strip()]

    @property
    def admin_email_set(self) -> set:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    def check_production(self):
        if self.app_env == "production":
            bad = [n for n, v in (("APP_SECRET_KEY", self.app_secret_key),
                                  ("APP_INTERNAL_TOKEN", self.app_internal_token))
                   if "change-me" in v or len(v) < 32]
            if bad:
                raise RuntimeError(f"Set strong values for {', '.join(bad)} in production (>= 32 chars)")


@lru_cache
def get_settings() -> Settings:
    return Settings()

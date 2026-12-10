"""Small in-process sliding-window rate limiter (single backend instance)."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple

from fastapi import HTTPException, Request, status


class RateLimiter:
    def __init__(self):
        self._hits: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)

    def check(self, bucket: str, key: str, limit: int, window_s: float = 60.0):
        now = time.monotonic()
        q = self._hits[(bucket, key)]
        while q and now - q[0] > window_s:
            q.popleft()
        if len(q) >= limit:
            retry = int(window_s - (now - q[0])) + 1
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests, slow down",
                                headers={"Retry-After": str(retry)})
        q.append(now)

    def prune(self):
        now = time.monotonic()
        for k in [k for k, q in self._hits.items() if not q or now - q[-1] > 120]:
            self._hits.pop(k, None)


def client_ip(request: Request) -> str:
    # The reverse proxy (Caddy) sets X-Forwarded-For; uvicorn runs with --proxy-headers
    # restricted to the proxy address, so request.client.host is already the real client.
    return request.client.host if request.client else "unknown"


def limit(bucket: str, setting_name: str):
    """Per-client-IP limit as a route dependency. Per-user limits are applied
    inside handlers after authentication (see session creation)."""
    async def dependency(request: Request):
        settings = request.app.state.settings
        request.app.state.rate_limiter.check(bucket, client_ip(request), getattr(settings, setting_name))
    return dependency

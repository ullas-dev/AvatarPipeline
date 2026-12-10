"""OpenAvatarChat worker registry, health probing and signalling proxy.

Each worker is one OpenAvatarChat process with ``concurrent_limit: 1``
(MuseTalk / FlashHead). The backend never assumes a worker can serve more
sessions than its configured capacity.

Signalling uses the endpoints OpenAvatarChat actually exposes (fastrtc
``Stream.mount``): ``POST /webrtc/offer`` with ``{sdp, type, webrtc_id}`` for
the offer and ``{candidate, webrtc_id, type: "ice-candidate"}`` for trickle
ICE. The ``webrtc_id`` becomes the OpenAvatarChat session id.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from ..config import WorkerSpec

log = logging.getLogger("app.workers")


class WorkerError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 502):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


@dataclass
class WorkerState:
    spec: WorkerSpec
    healthy: bool = False
    last_check: float = 0.0
    last_error: Optional[str] = None
    busy_until: float = 0.0          # worker reported concurrency limit; back off briefly

    @property
    def id(self):
        return self.spec.id

    def available(self) -> bool:
        return self.healthy and time.monotonic() >= self.busy_until


class WorkerPool:
    def __init__(self, specs: List[WorkerSpec], verify_tls: bool, timeout_s: float,
                 transport: Optional[httpx.AsyncBaseTransport] = None):
        self.workers: Dict[str, WorkerState] = {s.id: WorkerState(s) for s in specs}
        self._client = httpx.AsyncClient(verify=verify_tls, timeout=timeout_s, transport=transport)

    async def close(self):
        await self._client.aclose()

    def get(self, worker_id: str) -> Optional[WorkerState]:
        return self.workers.get(worker_id)

    def pick(self, used: Dict[str, int]) -> Optional[WorkerState]:
        """Least-loaded healthy worker with free capacity."""
        candidates = [w for w in self.workers.values()
                      if w.available() and used.get(w.id, 0) < w.spec.capacity]
        candidates.sort(key=lambda w: (used.get(w.id, 0) / w.spec.capacity, w.id))
        return candidates[0] if candidates else None

    def total_capacity(self) -> int:
        return sum(w.spec.capacity for w in self.workers.values())

    # ------------------------------------------------------------------ health
    async def probe(self, worker: WorkerState):
        try:
            r = await self._client.get(f"{worker.spec.url}/openavatarchat/initconfig", timeout=5.0)
            worker.healthy = r.status_code == 200
            worker.last_error = None if worker.healthy else f"HTTP {r.status_code}"
        except Exception as e:
            worker.healthy = False
            worker.last_error = type(e).__name__
        worker.last_check = time.time()

    async def probe_all(self):
        await asyncio.gather(*(self.probe(w) for w in self.workers.values()))

    # ------------------------------------------------------------------ signalling
    async def _post_offer_endpoint(self, worker: WorkerState, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            r = await self._client.post(f"{worker.spec.url}/webrtc/offer", json=body)
        except httpx.TimeoutException as e:
            raise WorkerError("WORKER_TIMEOUT", "The avatar worker did not answer in time", 504) from e
        except httpx.HTTPError as e:
            worker.healthy = False
            raise WorkerError("WORKER_UNAVAILABLE", "The avatar worker is unavailable", 503) from e
        if r.status_code != 200:
            raise WorkerError("WORKER_ERROR", f"Avatar worker returned HTTP {r.status_code}", 502)
        try:
            return r.json()
        except ValueError as e:
            raise WorkerError("WORKER_ERROR", "Avatar worker returned an invalid response", 502) from e

    async def send_offer(self, worker: WorkerState, sdp: str, sdp_type: str, webrtc_id: str) -> Dict[str, str]:
        data = await self._post_offer_endpoint(worker, {"sdp": sdp, "type": sdp_type, "webrtc_id": webrtc_id})
        if data.get("status") == "failed":
            err = (data.get("meta") or {}).get("error", "unknown")
            if err == "concurrency_limit_reached":
                worker.busy_until = time.monotonic() + 5
                raise WorkerError("WORKER_BUSY", "The avatar is still busy with a previous connection", 503)
            raise WorkerError("NEGOTIATION_FAILED", f"WebRTC negotiation failed: {err}", 502)
        if not data.get("sdp") or data.get("type") != "answer":
            raise WorkerError("NEGOTIATION_FAILED", "Avatar worker did not return an SDP answer", 502)
        return {"sdp": data["sdp"], "type": data["type"]}

    async def send_ice_candidate(self, worker: WorkerState, webrtc_id: str, candidate: Dict[str, Any]) -> bool:
        data = await self._post_offer_endpoint(
            worker, {"candidate": candidate, "webrtc_id": webrtc_id, "type": "ice-candidate"})
        return data.get("status") == "success"

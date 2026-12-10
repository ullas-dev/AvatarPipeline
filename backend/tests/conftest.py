import json
import os
import sys

import httpx
import pytest
import pytest_asyncio

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


class FakeOACWorker:
    """Implements the OpenAvatarChat (fastrtc) signalling contract:
    POST /webrtc/offer {sdp,type,webrtc_id} -> {sdp,type:'answer'} or {status:'failed',meta:{error}}
    POST /webrtc/offer {candidate,webrtc_id,type:'ice-candidate'} -> {status:'success'}"""

    def __init__(self):
        self.offers, self.candidates = [], []
        self.healthy = True
        self.fail_with = None
        self.connections = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openavatarchat/initconfig":
            return httpx.Response(200 if self.healthy else 503, json={"rtc_configuration": None})
        if request.url.path == "/webrtc/offer":
            body = json.loads(request.content)
            if body.get("type") == "ice-candidate":
                if body["webrtc_id"] not in self.connections:
                    return httpx.Response(200, json={"status": "failed", "meta": {"error": "unknown_connection"}})
                self.candidates.append(body)
                return httpx.Response(200, json={"status": "success"})
            if self.fail_with:
                return httpx.Response(200, json={"status": "failed", "meta": {"error": self.fail_with}})
            self.offers.append(body)
            self.connections.add(body["webrtc_id"])
            return httpx.Response(200, json={"sdp": "v=0 answer-for-" + body["webrtc_id"], "type": "answer"})
        return httpx.Response(404)


def make_settings(tmp_path, **kw):
    base = dict(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/test.db",
        oac_workers="worker-1=https://w1:8282",
        app_secret_key="test-secret-key-0123456789abcdef",
        app_internal_token="internal-token-0123456789abcdef",
        admin_emails="admin@example.com",
        max_concurrent_sessions=1,
        rate_limit_auth_per_min=1000, rate_limit_session_create_per_min=1000,
        rate_limit_signalling_per_min=10000,
        turn_urls="turn:turn.example.com:3478", turn_shared_secret="turn-secret",
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


@pytest.fixture
def worker():
    return FakeOACWorker()


@pytest_asyncio.fixture
async def make_client(tmp_path, worker):
    stack = []

    async def factory(**settings_kw):
        app = create_app(make_settings(tmp_path, **settings_kw), worker_transport=httpx.MockTransport(worker.handler),
                         run_background=False)
        ctx = app.router.lifespan_context(app)
        await ctx.__aenter__()
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        stack.append((ctx, client))
        client.app = app
        return client

    yield factory
    for ctx, client in stack:
        await client.aclose()
        await ctx.__aexit__(None, None, None)


async def register(client, email, password="password123", name="User"):
    r = await client.post("/api/auth/register", json={"email": email, "password": password, "display_name": name})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}

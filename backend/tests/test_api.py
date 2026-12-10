from datetime import timedelta

import pytest
from sqlalchemy import update

from app.db import utcnow
from app.models import ConversationSession
from conftest import register

pytestmark = pytest.mark.asyncio
INTERNAL = {"X-Internal-Token": "internal-token-0123456789abcdef"}
OFFER = {"sdp": "v=0 fake browser offer", "type": "offer"}


# ---------------------------------------------------------------- auth
async def test_auth_flow(make_client):
    c = await make_client()
    h = await register(c, "alice@example.com")
    me = await c.get("/api/auth/me", headers=h)
    assert me.status_code == 200 and me.json()["email"] == "alice@example.com"
    assert me.json()["is_admin"] is False
    dup = await c.post("/api/auth/register", json={"email": "ALICE@example.com", "password": "password123",
                                                   "display_name": "x"})
    assert dup.status_code == 409
    bad = await c.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong-pass"})
    assert bad.status_code == 401
    ok = await c.post("/api/auth/login", json={"email": "alice@example.com", "password": "password123"})
    assert ok.status_code == 200
    assert (await c.get("/api/auth/me")).status_code == 401
    assert (await c.get("/api/auth/me", headers={"Authorization": "Bearer garbage"})).status_code == 401


async def test_short_password_rejected(make_client):
    c = await make_client()
    r = await c.post("/api/auth/register", json={"email": "a@example.com", "password": "short", "display_name": "a"})
    assert r.status_code == 422


async def test_login_rate_limited(make_client):
    c = await make_client(rate_limit_auth_per_min=3)
    codes = [(await c.post("/api/auth/login", json={"email": "x@example.com", "password": "nope"})).status_code
             for _ in range(5)]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]


# ---------------------------------------------------------------- sessions + signalling
async def test_session_offer_is_proxied_with_server_issued_webrtc_id(make_client, worker):
    c = await make_client()
    h = await register(c, "alice@example.com")
    s = (await c.post("/api/sessions", json={"system_prompt": "You are a museum guide."}, headers=h)).json()
    assert s["status"] == "ready"

    r = await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)
    assert r.status_code == 200, r.text
    answer = r.json()
    assert answer["type"] == "answer"
    sent = worker.offers[0]
    assert sent["sdp"] == OFFER["sdp"] and sent["webrtc_id"] == answer["connection_id"]
    assert len(answer["connection_id"]) == 32           # unguessable, issued by the backend

    ice = await c.post(f"/api/sessions/{s['id']}/webrtc/ice", headers=h,
                       json={"connection_id": answer["connection_id"],
                             "candidate": {"candidate": "candidate:1 1 udp 1 1.2.3.4 5 typ host", "sdpMid": "0"}})
    assert ice.json() == {"status": "success"}

    con = await c.post(f"/api/sessions/{s['id']}/connected", json={"connection_id": answer["connection_id"]},
                       headers=h)
    assert con.json()["status"] == "active" and con.json()["started_at"]

    end = await c.post(f"/api/sessions/{s['id']}/end", json={"reason": "user_ended"}, headers=h)
    assert end.json()["status"] == "ended"
    again = await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)
    assert again.status_code == 410


async def test_duplicate_session_prevention_and_replace(make_client):
    c = await make_client(max_concurrent_sessions=2, oac_workers="w1=https://w1:8282,w2=https://w2:8282")
    h = await register(c, "alice@example.com")
    first = (await c.post("/api/sessions", json={}, headers=h)).json()
    dup = await c.post("/api/sessions", json={}, headers=h)
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "DUPLICATE_SESSION"
    assert dup.json()["error"]["session_id"] == first["id"]
    second = await c.post("/api/sessions", json={"replace_existing": True}, headers=h)
    assert second.status_code == 201
    old = (await c.get(f"/api/sessions/{first['id']}", headers=h)).json()
    assert old["status"] == "ended" and old["end_reason"] == "replaced"


async def test_capacity_queue_and_promotion(make_client):
    c = await make_client(max_concurrent_sessions=1)
    ha = await register(c, "a@example.com")
    hb = await register(c, "b@example.com")
    a = (await c.post("/api/sessions", json={}, headers=ha)).json()
    b = (await c.post("/api/sessions", json={}, headers=hb)).json()
    assert a["status"] == "ready"
    assert b["status"] == "queued" and b["queue_position"] == 1
    busy = await c.post(f"/api/sessions/{b['id']}/webrtc/offer", json=OFFER, headers=hb)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "QUEUED"
    await c.post(f"/api/sessions/{a['id']}/end", json={}, headers=ha)
    b2 = (await c.post(f"/api/sessions/{b['id']}/heartbeat", headers=hb)).json()
    assert b2["status"] == "ready"


async def test_two_users_on_two_workers_are_isolated(make_client, worker):
    c = await make_client(max_concurrent_sessions=2, oac_workers="w1=https://w1:8282,w2=https://w2:8282")
    ha = await register(c, "a@example.com")
    hb = await register(c, "b@example.com")
    a = (await c.post("/api/sessions", json={}, headers=ha)).json()
    b = (await c.post("/api/sessions", json={}, headers=hb)).json()
    assert a["status"] == b["status"] == "ready"
    pool = c.app.state.workers
    async with c.app.state.db.sessionmaker() as db:
        usage = await c.app.state.sessions.worker_usage(db)
    assert usage == {"w1": 1, "w2": 1}                  # one session per worker (concurrent_limit 1)
    assert pool.total_capacity() == 2

    # user B cannot see, signal into, end or read user A's session
    for method, path, body in [("get", f"/api/sessions/{a['id']}", None),
                               ("post", f"/api/sessions/{a['id']}/webrtc/offer", OFFER),
                               ("post", f"/api/sessions/{a['id']}/end", {}),
                               ("get", f"/api/sessions/{a['id']}/transcript", None)]:
        r = await getattr(c, method)(path, headers=hb, **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (path, r.status_code)
    # and cannot use A's connection id through B's own session
    ans_a = (await c.post(f"/api/sessions/{a['id']}/webrtc/offer", json=OFFER, headers=ha)).json()
    r = await c.post(f"/api/sessions/{b['id']}/webrtc/ice", headers=hb,
                     json={"connection_id": ans_a["connection_id"], "candidate": {"candidate": "x"}})
    assert r.status_code == 404


async def test_worker_busy_and_negotiation_failure_are_reported(make_client, worker):
    c = await make_client()
    h = await register(c, "a@example.com")
    s = (await c.post("/api/sessions", json={}, headers=h)).json()
    worker.fail_with = "concurrency_limit_reached"
    r = await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)
    assert r.status_code == 503 and r.json()["error"]["code"] == "WORKER_BUSY"
    worker.fail_with = "connection_already_exists"
    c.app.state.workers.get("worker-1").busy_until = 0
    r = await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)
    assert r.status_code == 502 and r.json()["error"]["code"] == "NEGOTIATION_FAILED"


async def test_unhealthy_worker_means_queue_not_fake_connection(make_client, worker):
    worker.healthy = False
    c = await make_client()
    h = await register(c, "a@example.com")
    s = (await c.post("/api/sessions", json={}, headers=h)).json()
    assert s["status"] == "queued"
    ready = await c.get("/api/health/ready")
    assert ready.status_code == 503


# ---------------------------------------------------------------- worker callbacks, transcript, alerts
async def test_internal_api_requires_token(make_client):
    c = await make_client()
    assert (await c.get("/internal/oac-sessions/abc")).status_code == 403
    assert (await c.get("/internal/oac-sessions/abc", headers={"X-Internal-Token": "wrong"})).status_code == 403


async def test_worker_callbacks_store_transcript_and_restore_context(make_client):
    c = await make_client()
    h = await register(c, "a@example.com")
    s = (await c.post("/api/sessions", json={"system_prompt": "Be brief."}, headers=h)).json()
    conn = (await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)).json()["connection_id"]

    cfg = (await c.get(f"/internal/oac-sessions/{conn}", headers=INTERNAL)).json()
    assert cfg["app_session_id"] == s["id"] and cfg["system_prompt"] == "Be brief." and cfg["history"] == []

    for role, text, intr in [("user", "My name is John.", False), ("assistant", "Nice to meet you, John.", False),
                             ("user", "Explain it", False), ("assistant", "Let me explain", True)]:
        r = await c.post(f"/internal/oac-sessions/{conn}/messages", headers=INTERNAL,
                         json={"role": role, "text": text, "interrupted": intr})
        assert r.status_code == 204

    # reconnect: new connection id, same app session, history restored for the LLM
    conn2 = (await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)).json()["connection_id"]
    assert conn2 != conn
    cfg2 = (await c.get(f"/internal/oac-sessions/{conn2}", headers=INTERNAL)).json()
    assert [m["text"] for m in cfg2["history"]][:2] == ["My name is John.", "Nice to meet you, John."]
    assert cfg2["history"][-1]["interrupted"] is True

    tr = (await c.get(f"/api/sessions/{s['id']}/transcript", headers=h)).json()
    assert len(tr) == 4 and tr[0]["role"] == "user"


async def test_worker_errors_surface_once_as_alerts(make_client):
    c = await make_client()
    h = await register(c, "a@example.com")
    s = (await c.post("/api/sessions", json={}, headers=h)).json()
    conn = (await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)).json()["connection_id"]
    await c.post(f"/internal/oac-sessions/{conn}/metrics", headers=INTERNAL,
                 json={"name": "llm_error", "data": {"code": "http_500"}})
    await c.post(f"/internal/oac-sessions/{conn}/metrics", headers=INTERNAL,
                 json={"name": "llm_first_token", "value_ms": 640})
    hb1 = (await c.post(f"/api/sessions/{s['id']}/heartbeat", headers=h)).json()
    assert [a["type"] for a in hb1["alerts"]] == ["llm_error"]
    hb2 = (await c.post(f"/api/sessions/{s['id']}/heartbeat", headers=h)).json()
    assert hb2["alerts"] == []


# ---------------------------------------------------------------- cleanup
async def test_cleanup_ends_abandoned_sessions_and_frees_capacity(make_client):
    c = await make_client(heartbeat_timeout_s=45)
    ha = await register(c, "a@example.com")
    hb = await register(c, "b@example.com")
    a = (await c.post("/api/sessions", json={}, headers=ha)).json()
    b = (await c.post("/api/sessions", json={}, headers=hb)).json()
    assert b["status"] == "queued"
    async for db in c.app.state.db.session():
        await db.execute(update(ConversationSession).where(ConversationSession.id == a["id"])
                         .values(last_seen_at=utcnow() - timedelta(seconds=120)))
        await db.commit()
    ended = await c.app.state.sessions.cleanup()
    assert ended.get("heartbeat_timeout") == 1
    assert (await c.get(f"/api/sessions/{a['id']}", headers=ha)).json()["end_reason"] == "heartbeat_timeout"
    assert (await c.get(f"/api/sessions/{b['id']}", headers=hb)).json()["status"] == "ready"


async def test_max_duration_enforced(make_client):
    c = await make_client(session_max_duration_s=60)
    h = await register(c, "a@example.com")
    s = (await c.post("/api/sessions", json={}, headers=h)).json()
    conn = (await c.post(f"/api/sessions/{s['id']}/webrtc/offer", json=OFFER, headers=h)).json()["connection_id"]
    await c.post(f"/api/sessions/{s['id']}/connected", json={"connection_id": conn}, headers=h)
    async for db in c.app.state.db.session():
        await db.execute(update(ConversationSession).where(ConversationSession.id == s["id"])
                         .values(started_at=utcnow() - timedelta(seconds=61)))
        await db.commit()
    assert (await c.app.state.sessions.cleanup()).get("max_duration") == 1


# ---------------------------------------------------------------- ICE, admin, secrets
async def test_ice_servers_use_short_lived_turn_credentials(make_client):
    c = await make_client()
    h = await register(c, "a@example.com")
    body = (await c.get("/api/rtc/ice-servers", headers=h)).text
    assert "turn-secret" not in body                     # shared secret never leaves the backend
    data = (await c.get("/api/rtc/ice-servers", headers=h)).json()
    turn = [s for s in data["iceServers"] if any(u.startswith("turn:") for u in s["urls"])][0]
    expiry = int(turn["username"].split(":")[0])
    assert expiry > utcnow().timestamp() and turn["credential"]


async def test_admin_overview_requires_admin(make_client):
    c = await make_client()
    user = await register(c, "a@example.com")
    admin = await register(c, "admin@example.com")
    assert (await c.get("/api/admin/overview", headers=user)).status_code == 403
    r = await c.get("/api/admin/overview", headers=admin)
    assert r.status_code == 200
    body = r.json()
    assert body["workers"][0]["id"] == "worker-1" and body["capacity"]["worker_slots"] == 1


async def test_client_metrics_are_whitelisted(make_client):
    c = await make_client()
    h = await register(c, "a@example.com")
    s = (await c.post("/api/sessions", json={}, headers=h)).json()
    ok = await c.post(f"/api/sessions/{s['id']}/metrics", headers=h,
                      json={"name": "response_latency", "value_ms": 1800})
    assert ok.status_code == 204
    bad = await c.post(f"/api/sessions/{s['id']}/metrics", headers=h, json={"name": "anything", "value_ms": 1})
    assert bad.status_code == 422


async def test_production_refuses_default_secrets(tmp_path):
    from app.main import create_app
    from conftest import make_settings
    with pytest.raises(RuntimeError):
        create_app(make_settings(tmp_path, app_env="production", app_secret_key="dev-insecure-change-me-xxxx"))

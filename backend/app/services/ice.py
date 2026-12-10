"""ICE server configuration for browsers.

With coturn ``use-auth-secret``/``static-auth-secret`` the backend issues
short-lived TURN credentials (TURN REST API: username = "<expiry>:<user>",
credential = base64(HMAC-SHA1(secret, username))), so no long-lived TURN
password ever reaches the browser.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Dict, List

from ..config import Settings


def _split(raw: str) -> List[str]:
    return [u.strip() for u in raw.split(",") if u.strip()]


def turn_rest_credentials(secret: str, user_id: str, ttl_s: int, now: float = None):
    expiry = int((now if now is not None else time.time()) + ttl_s)
    username = f"{expiry}:{user_id}"
    credential = base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()
    return username, credential


def ice_servers_for(settings: Settings, user_id: str) -> Dict:
    servers: List[Dict] = []
    stun = _split(settings.stun_urls)
    if stun:
        servers.append({"urls": stun})
    turn = _split(settings.turn_urls)
    if turn:
        if settings.turn_shared_secret:
            username, credential = turn_rest_credentials(settings.turn_shared_secret, user_id,
                                                         settings.turn_credential_ttl_s)
            servers.append({"urls": turn, "username": username, "credential": credential})
        elif settings.turn_username and settings.turn_credential:
            servers.append({"urls": turn, "username": settings.turn_username,
                            "credential": settings.turn_credential})
    return {"iceServers": servers, "ttl_s": settings.turn_credential_ttl_s if turn else None}

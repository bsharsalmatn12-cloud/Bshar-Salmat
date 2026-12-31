"""Stateless session tokens (HMAC-SHA256). No broker data stored."""
import base64
import hashlib
import hmac
import json
import os
import time

TOKEN_TTL = 86400  # 24 hours


def _secret() -> bytes:
    key = os.getenv("MX16_SESSION_SECRET", "")
    if len(key) < 32:
        raise RuntimeError("MX16_SESSION_SECRET must be >= 32 chars")
    return key.encode()


def issue(device_id: str) -> str:
    now = int(time.time())
    payload = {"sub": device_id, "iat": now, "exp": now + TOKEN_TTL}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    sig = hmac.new(_secret(), b64.encode(), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify(token: str) -> dict:
    if not token or "." not in token:
        raise ValueError("Invalid token format")
    b64, sig = token.split(".", 1)
    expected = hmac.new(_secret(), b64.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise ValueError("Invalid signature")
    raw = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
    payload = json.loads(raw)
    if payload.get("exp", 0) < time.time():
        raise ValueError("Expired")
    return payload

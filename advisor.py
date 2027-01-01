"""Optional DO701 market description. Does not receive a platform identifier or authorize orders."""
from __future__ import annotations

import hmac
import http.client
import json
import math
import os
import secrets
import ssl
import threading
import time
from collections import deque

from flask import Blueprint, jsonify, request
from control import available, admin_error

ai = Blueprint("advisor", __name__)
MODEL = "deepseek-flash-latest"
PATH = "/api/v1/ai"
HOST = "api.experientiallabs.ai"
MODES = ("UP", "DOWN", "RANGE", "WAIT")
REASONS = ("momentum", "breakout", "exhaustion", "mixed", "flat", "reversal")
INSTRUCTION = (
    "Describe the most recent pattern in a simulated one-minute chart. Input contains "
    "30 consecutive closed OHLC bars, oldest first, rebased to 100. Never give an order. "
    "Output only JSON with exactly two fields. trend: UP, DOWN, RANGE or WAIT. "
    "reason: momentum, breakout, exhaustion, mixed, flat or reversal. "
    "When ambiguous return {\"trend\":\"WAIT\",\"reason\":\"mixed\"}."
)


def configured():
    v = os.environ.get("XPL_API_KEY", "").strip()
    return bool(v) and v.isascii() and v.isprintable() and not any(c.isspace() for c in v)


def fail(reason, code):
    return jsonify(ok=False, error=reason, cloudExecution=False), code


def body(*names):
    try:
        raw = request.get_json(silent=True)
    except (RecursionError, ValueError):
        return None
    return raw if isinstance(raw, dict) and set(raw) == set(names) else None


# Only codes documented by the provider, never a raw upstream message, link or body.
ACCOUNT_CODES = frozenset({
    "card_required", "email_unverified", "org_under_review", "insufficient_credits",
    "model_requires_payment", "model_requires_purchase", "free_limit_reached",
    "promo_credits_now", "free_tier_requires_payment", "promotion_ended",
})


class ProviderFailure(Exception):
    def __init__(self, category, detail=None):
        super().__init__(category)
        self.detail = detail if isinstance(detail, str) and detail in ACCOUNT_CODES else None


def account_issue(response):
    try:
        raw = response.read(8193)
        if len(raw) > 8192:
            return None
        obj = json.loads(raw)
        error = obj.get("error", obj)
        for code in (error.get("code"), error.get("type"), obj.get("code")):
            if isinstance(code, str) and code in ACCOUNT_CODES:
                return code
    except (ValueError, TypeError, AttributeError, RecursionError, OSError, http.client.HTTPException):
        pass
    return None


def request_model(bars):
    """One HTTPS request to a fixed host. No redirects, arbitrary chat, tools or response passthrough."""
    prompt = json.dumps(bars, allow_nan=False, separators=(",", ":")) if bars else (
        'Readiness test without data. Return only {"trend":"WAIT","reason":"mixed"}.')
    payload = json.dumps({"model": MODEL, "max_tokens": 300, "messages": [
        {"role": "system", "content": INSTRUCTION}, {"role": "user", "content": prompt}
    ]}).encode()
    started = time.monotonic()
    conn = http.client.HTTPSConnection(HOST, timeout=8, context=ssl.create_default_context())
    try:
        conn.request("POST", "/v1/chat/completions", payload, {
            "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": "DO701/18.1",
            "Authorization": "Bearer " + os.environ["XPL_API_KEY"].strip()
        })
        res = conn.getresponse()
        if res.status != 200:
            print("DO701 AI upstream HTTP", int(res.status), flush=True)
        if res.status == 402:
            raise ProviderFailure("plan_limit", account_issue(res))
        if res.status in (401, 403):
            raise ProviderFailure("provider_denied")
        if res.status == 429:
            raise ProviderFailure("quota")
        if res.status != 200:
            codes = {400:"request_rejected", 404:"model_unavailable",
                     408:"timeout", 422:"request_rejected", 451:"provider_denied",
                     500:"provider_down", 502:"provider_down", 503:"provider_down", 504:"timeout"}
            raise ProviderFailure(codes.get(res.status, "provider_error"))
        raw = res.read(32769)
        if len(raw) > 32768:
            raise ProviderFailure("format")
        if time.monotonic() - started > 10:
            raise ProviderFailure("timeout")
        choice = json.loads(raw)["choices"][0]
        if not isinstance(choice, dict) or choice.get("finish_reason") not in (None, "stop"):
            raise ProviderFailure("format")
        out = choice["message"]["content"]
        if not isinstance(out, str) or len(out) > 512:
            raise ProviderFailure("format")
        out = out.strip()
        if out.startswith("```json") and out.endswith("```"):
            out = out[7:-3].strip()
        obj = json.loads(out)
        if (not isinstance(obj, dict) or set(obj) != {"trend", "reason"}
                or obj["trend"] not in MODES or obj["reason"] not in REASONS
                or (bars is None and obj["trend"] != "WAIT")):
            raise ProviderFailure("format")
        return obj
    except TimeoutError:
        raise ProviderFailure("timeout") from None
    except (OSError, http.client.HTTPException):
        raise ProviderFailure("network") from None
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        raise ProviderFailure("format") from None
    finally:
        conn.close()


class Link:
    """Single worker, single paired phone. All capabilities disappear on restart."""
    def __init__(self):
        self.lock = threading.Lock()
        self.inflight = threading.Lock()
        self.code, self.client = "", ""
        self.until = self.expiry = 0
        self.tries = 0
        self.next_pair = 0
        self.calls = deque()
        self.checked = 0
        self.status = "untested"
        self.booted = False

    def revoke(self):
        self.client = self.code = ""
        self.expiry = self.until = 0

    def authorized(self, auth):
        return (bool(self.client) and time.monotonic() < self.expiry
                and hmac.compare_digest(auth, ("Bearer " + self.client).encode()))

    def run(self, bars=None):
        if not self.inflight.acquire(blocking=False):
            raise ProviderFailure("busy")
        try:
            with self.lock:
                if bars is not None and self.status == "plan_limit":
                    raise ProviderFailure("plan_limit")
                now = time.monotonic()
                while self.calls and now - self.calls[0] >= 60:
                    self.calls.popleft()
                if len(self.calls) >= 5 or (self.calls and now < self.calls[-1] + 5):
                    raise ProviderFailure("slow_down")
                self.calls.append(now)
            try:
                result = request_model(bars)
            except ProviderFailure as exc:
                with self.lock:
                    self.status, self.checked = str(exc), int(time.time())
                raise
            with self.lock:
                self.status, self.checked = "verified", int(time.time())
            return result
        finally:
            self.inflight.release()


link = Link()


def info():
    with link.lock:
        return dict(model=MODEL, configured=configured(), pairing=available() and configured(), linkCheck=True,
                    status=link.status if configured() else "disabled", checked=link.checked)


@ai.after_request
def cors(response):
    if response.status_code == 429:
        response.headers["Retry-After"] = "1" if request.path == PATH + "/pair" else "60"
    if request.path in {PATH + "/pair", PATH + "/review", PATH + "/link"}:
        response.headers["Access-Control-Expose-Headers"] = "Retry-After"
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        response.headers["Access-Control-Max-Age"] = "600"
    return response


@ai.post(PATH + "/admin")
def administer():
    error = admin_error()
    if error is not None:
        return error
    data = body("action")
    if not data or data["action"] not in ("issue", "revoke", "test"):
        return fail("invalid_action", 400)
    if data["action"] == "revoke":
        with link.lock:
            link.revoke()
        return jsonify(ok=True)
    if not configured():
        return fail("not_configured", 503)
    if data["action"] == "test":
        try:
            link.run()
        except ProviderFailure as exc:
            if str(exc) == "plan_limit":
                return jsonify(ok=False, error="plan_limit", detail=exc.detail, cloudExecution=False), 402
            return model_error(exc)
        return jsonify(ok=True, model=MODEL)
    with link.lock:
        # A new code supersedes earlier codes. Switch phones only on successful redemption.
        link.code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(12))
        link.until, link.tries = time.monotonic() + 180, 0
        link.next_pair = 0
        return jsonify(ok=True, code=link.code, ttl=180)


@ai.post(PATH + "/pair")
def pair():
    data = body("code")
    if not configured() or not available():
        return fail("not_configured", 503)
    if not data or not isinstance(data["code"], str) or len(data["code"]) != 12:
        return fail("invalid_code", 400)
    with link.lock:
        now = time.monotonic()
        if not link.code or now >= link.until or link.tries >= 6:
            return fail("expired_code", 401)
        if now < link.next_pair:
            return fail("slow_down", 429)
        if not hmac.compare_digest(link.code.encode(), data["code"].encode("utf-8", "replace")):
            link.tries += 1
            link.next_pair = now + 1
            return fail("invalid_code", 401)
        link.revoke()
        link.client, link.expiry = secrets.token_urlsafe(32), now + 86400
        return jsonify(ok=True, access=link.client, ttl=86400)


@ai.post(PATH + "/link")
def check_link():
    """Confirm device authorization without consuming a single model call."""
    if not configured() or not available():
        return fail("not_configured", 503)
    if body() is None:
        return fail("invalid_request", 400)
    auth = request.headers.get("Authorization", "").encode()
    with link.lock:
        if not link.authorized(auth):
            return fail("pair_again", 401)
        ttl = max(0, math.floor(link.expiry - time.monotonic()))
        return jsonify(ok=True, ttl=ttl, cloudExecution=False)


def valid_bars(bars):
    if not isinstance(bars, list) or len(bars) != 30:
        return False
    for row in bars:
        if not isinstance(row, list) or len(row) != 4:
            return False
        if not all(type(x) in (float, int) and 0 < x < 10000 and math.isfinite(x) for x in row):
            return False
        o, hi, lo, c = row
        if not (lo <= min(o, c) <= max(o, c) <= hi):
            return False
    return bars[0][0] == 100


def model_error(exc):
    # Preserve the distinction between an account restriction and a network issue.
    codes = {"plan_limit": 402, "slow_down": 429, "busy": 429, "quota": 429,
             "timeout": 504, "provider_down": 503}
    return fail(str(exc), codes.get(str(exc), 502))


@ai.post(PATH + "/review")
def review():
    if not configured() or not available():
        return fail("not_configured", 503)
    auth = request.headers.get("Authorization", "").encode()
    with link.lock:
        if not link.authorized(auth):
            return fail("pair_again", 401)
    data = body("bars", "closedAt")
    if not data or type(data["closedAt"]) is not int or not valid_bars(data["bars"]):
        return fail("invalid_chart", 400)
    stamp = data["closedAt"]
    if stamp != int(time.time() // 60) * 60:
        return fail("stale", 409)
    try:
        result = link.run(data["bars"])
    except ProviderFailure as exc:
        return model_error(exc)
    with link.lock:
        if not link.authorized(auth):
            return fail("pair_again", 401)
    if stamp != int(time.time() // 60) * 60:
        return fail("stale", 409)
    return jsonify(ok=True, cloudExecution=False, model=MODEL, closedAt=stamp, **result)


def check_on_boot():
    """Hosting diagnostics are opt-in only. By default an admin explicitly tests the model."""
    if not configured() or os.getenv("DO701_AI_CHECK") != "1":
        return None
    with link.lock:
        if link.booted:
            return None
        link.booted = True
        link.status = "checking"

    def check():
        try:
            link.run()
        except ProviderFailure as error:
            with link.lock:
                if link.status == "checking":
                    link.status, link.checked = str(error), int(time.time())
        except Exception as exc:
            print("DO701 AI exception class:", type(exc).__name__, flush=True)
            with link.lock:
                link.status, link.checked = "provider_error", int(time.time())
        finally:
            print("DO701 AI check:", info()["status"], flush=True)

    worker = threading.Thread(target=check, daemon=True, name="model-check")
    worker.start()
    return worker

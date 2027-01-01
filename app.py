"""ASTRA MX 16 control plane + price hub + AI endpoint."""
from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from flask import Flask, jsonify, request
from flask_sock import Sock

from control import initialize, panel, ROUTE
import sessions
from price_feed import feed

VERSION = "MX16-price-hub-1.3"
STARTED = time.monotonic()

app = Flask(__name__, static_folder=None)
initialize()
app.register_blueprint(panel)
app.config["MAX_CONTENT_LENGTH"] = 8192
sock = Sock(app)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def failure(message: str, code: int):
    return jsonify({"ok": False, "error": message}), code


@app.after_request
def public_headers(response):
    if request.path in ("/", "/health", "/status", "/api/symbols",
                        "/api/session", "/api/signal", "/sync-session",
                        "/test-ai", "/api/ai") or (
            request.path == ROUTE and request.method in ("GET", "HEAD")):
        response.headers["Access-Control-Allow-Origin"] = "*"
        if request.path in ("/api/session", "/sync-session", "/api/ai"):
            response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        else:
            response.headers["Access-Control-Allow-Methods"] = "GET, HEAD"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    if request.is_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Robots-Tag"] = "noindex"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/")
def home():
    return jsonify({
        "service": "ASTRA MX16 control + price hub",
        "version": VERSION,
        "status": "running",
        "cloudExecution": False,
        "priceFeed": "yahoo",
        "health": "/health",
        "admin": "/admin",
        "strategy": ROUTE,
        "session": "/api/session",
        "symbols": "/api/symbols",
        "ws": "/ws/prices",
        "testAi": "/test-ai",
        "ai": "/api/ai",
    })


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "status": "ok",
        "version": VERSION,
        "priceFeed": "yahoo",
        "sessionConnected": False,
        "uptimeSec": round(time.monotonic() - STARTED, 3),
        "serverTime": utc_now(),
        "cloudExecution": False,
    })


@app.get("/status")
def status():
    return jsonify({
        "ok": True,
        "online": True,
        "status": "running",
        "serverTime": utc_now(),
        "cloudExecution": False,
        "priceFeed": "yahoo",
        "sessionConnected": False,
        "latestSymbols": sorted(feed.get_latest().keys()),
    })


@app.get("/api/symbols")
def symbols():
    return jsonify({"ok": True, "symbols": feed.symbols})


@app.post("/api/session")
def create_session():
    try:
        data = request.get_json(silent=True) or {}
    except RecursionError:
        return failure("Invalid JSON", 400)
    device = data.get("device")
    if not isinstance(device, str) or not device or len(device) > 128:
        return failure("device required (string, <=128 chars)", 400)
    try:
        token = sessions.issue(device)
    except RuntimeError as e:
        return failure(str(e), 503)
    return jsonify({"ok": True, "token": token, "ttlSec": sessions.TOKEN_TTL})


@sock.route("/ws/prices")
def ws_prices(ws):
    token = request.args.get("token", "")
    try:
        sessions.verify(token)
    except Exception:
        ws.send(json.dumps({"type": "error", "error": "unauthorized"}))
        ws.close()
        return

    subscribed = set()

    def on_price(sym, data):
        if not subscribed or sym in subscribed:
            try:
                ws.send(json.dumps({"type": "price", "symbol": sym, **data}))
            except Exception:
                pass

    feed.subscribe(on_price)
    try:
        for sym, data in feed.get_latest().items():
            try:
                ws.send(json.dumps({"type": "price", "symbol": sym, **data}))
            except Exception:
                return
        while True:
            raw = ws.receive()
            if raw is None:
                break
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("type") == "subscribe":
                syms = msg.get("symbols", [])
                if isinstance(syms, list):
                    subscribed = {
                        s for s in syms
                        if isinstance(s, str) and s in feed.symbols
                    }
            elif msg.get("type") == "ping":
                ws.send(json.dumps({"type": "pong"}))
    except Exception:
        pass
    finally:
        feed.unsubscribe(on_price)


@app.route("/sync-session", methods=["POST", "OPTIONS"])
def legacy_sync_session():
    """Compatibility ACK for older clients; no session is transferred or stored."""
    if request.method == "OPTIONS":
        return "", 204
    try:
        data = request.get_json(silent=True)
    except RecursionError:
        return failure("Invalid JSON", 400)
    if not isinstance(data, dict) or set(data) != {"accountType", "amount", "scope"}:
        return failure("Only accountType, amount and scope are accepted", 400)
    if data["scope"] != "preferences-only" or data["accountType"] not in ("demo", "real"):
        return failure("Invalid preferences", 400)
    if isinstance(data["amount"], bool):
        return failure("Invalid amount", 400)
    try:
        amount = float(data["amount"])
    except (TypeError, ValueError, OverflowError):
        return failure("Invalid amount", 400)
    if not math.isfinite(amount) or not 0 < amount <= 1_000_000:
        return failure("Invalid amount", 400)
    return jsonify({
        "ok": True,
        "status": "running",
        "scope": "legacy-ack-only",
        "sessionConnected": False,
        "cloudExecution": False,
    })


@app.get("/api/signal")
def signal():
    return jsonify({
        "decision": "WAIT",
        "confidence": 0,
        "reason": "الخادم يبث الأسعار فقط ولا ينفّذ صفقات",
        "cloudExecution": False,
    })


# ============================================================
#  AI INTEGRATION (Experiential Labs)
# ============================================================
def _call_experiential(prompt: str, model: str = "deepseek-flash-latest") -> str:
    key = os.environ.get("XPL_API_KEY", "").strip()
    if not key:
        raise RuntimeError("XPL_API_KEY غير موجود في إعدادات السيرفر")

    url = "https://" + "api.experientiallabs.ai" + "/v1/chat/completions"
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        },
        method="POST",
    )

    with urllib.request.urlopen(req, timeout=25) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return body["choices"][0]["message"]["content"]


@app.get("/test-ai")
def test_ai():
    try:
        reply = _call_experiential("قل: الاتصال ناجح!")
        return jsonify({
            "ok": True,
            "version": VERSION,
            "reply": reply,
        })
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return jsonify({
            "ok": False,
            "version": VERSION,
            "status": e.code,
            "raw_response": err_body[:300],
        }), 500
    except Exception as e:
        return jsonify({
            "ok": False,
            "version": VERSION,
            "error": str(e),
        }), 500


@app.route("/api/ai", methods=["POST", "OPTIONS"])
def ask_ai():
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return failure("prompt required", 400)
    try:
        reply = _call_experiential(
            prompt.strip(),
            model=data.get("model", "deepseek-flash-latest"),
        )
        return jsonify({
            "ok": True,
            "reply": reply,
        })
    except Exception as e:
        return failure(str(e), 500)


@app.errorhandler(413)
def too_large(_error):
    return failure("Request too large", 413)


@app.errorhandler(404)
def not_found(_error):
    return failure("Not found", 404)


def startup():
    if len(os.getenv("MX16_SESSION_SECRET", "")) < 32:
        print("WARNING: MX16_SESSION_SECRET must be >= 32 chars", file=sys.stderr)
    feed.start()


startup()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid PORT")
    os.execv(sys.executable, [
        sys.executable, "-m", "gunicorn",
        "-k", "gthread",
        "--threads", "16",
        "--bind", f"0.0.0.0:{port}",
        "--timeout", "120",
        "app:app",
    ])

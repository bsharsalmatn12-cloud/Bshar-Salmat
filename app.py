"""DO701 control plane + price hub. No broker session, no execution."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import json
import math
import os
import threading
import sys
import time
from datetime import datetime, timezone

from flask import Flask, jsonify, request
from flask_sock import Sock

from control import initialize, panel, ROUTE, database, read
import sessions
import advisor
from price_feed import feed
import live_control

VERSION = "DO701-hub-1.7"
STARTED = time.monotonic()

import paper

app = Flask(__name__, static_folder=None)
initialize()
paper.init()
app.register_blueprint(paper.api)
app.register_blueprint(panel)
app.register_blueprint(advisor.ai)
app.config["MAX_CONTENT_LENGTH"] = 8192
app.config["SOCK_SERVER_OPTIONS"] = {"max_message_size": 8192}
sock = Sock(app)
sock.route("/ws/control")(live_control.stream)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def failure(message: str, code: int):
    return jsonify({"ok": False, "error": message}), code


@app.after_request
def public_headers(response):
    if request.path in ("/", "/health", "/status", "/api/symbols",
                        "/api/session", "/api/tunnel", "/api/signal", "/sync-session") or (
            request.path == ROUTE and request.method in ("GET", "HEAD")):
        response.headers["Access-Control-Allow-Origin"] = "*"
        if request.path == "/api/tunnel":
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        elif request.path == "/api/session":
            response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        elif request.path == "/sync-session":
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
        "service": "DO701 control + price hub",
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
        "controlStream": "/ws/control",
    })


@app.get("/health")
@app.get("/status")
def health():
    """Read the same persistent selection as the phone. Never report a broken store as healthy."""
    try:
        with closing(database()) as db:
            db.execute("PRAGMA busy_timeout=500")
            db.execute("PRAGMA query_only=1")
            state = read(db)
            if not isinstance(state["revision"], str) or len(state["revision"]) != 32 or any(
                ch not in "0123456789abcdef" for ch in state["revision"]
            ):
                raise sqlite3.DataError("Invalid revision")
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
        return jsonify(ok=False, status="unavailable", controlReady=False, priceFeed="yahoo",
                       sessionConnected=False, cloudExecution=False), 503
    extra = {"latestSymbols": sorted(feed.get_latest())} if request.path == "/status" else {}
    return jsonify(
        ok=True, online=True, pushControl=1, ai=advisor.info(), feedIntervalSec=300, referenceEnabled=len(os.getenv("MX16_SESSION_SECRET", "")) >= 32
        and os.getenv("DO701_FEED_DISABLED") != "1", otcFeed=False, **extra,
        status="ok" if request.path == "/health" else "running",
        paperVersion=1, paperEngine=bool(paper.NODE and paper.ENGINE.is_file()),
        version=VERSION, controlReady=state["configured"], controlPaused=state["paused"],
        priceFeed="yahoo", sessionConnected=False, cloudExecution=False,
        uptimeSec=round(time.monotonic()-STARTED, 3), serverTime=utc_now(),
    )


# Preserve the existing diagnostic echo, isolated from AI and strategy control.
@app.route("/api/tunnel", methods=["GET", "POST", "OPTIONS"])
def echo_http():
    if request.method == "OPTIONS":
        return jsonify(ok=True)
    try:
        payload = request.get_json(silent=True)
    except RecursionError:
        return failure("Invalid JSON", 400)
    if payload is not None and not isinstance(payload, dict):
        return failure("Object required", 400)
    return jsonify(status="connected", tunnel="open", echo=payload or {})


@sock.route("/ws")
def echo_socket(ws):
    try:
        while True:
            message = ws.receive(timeout=75)
            if not isinstance(message, str) or len(message) > 8192:
                return
            ws.send(json.dumps({"status": "connected", "received": message}))
    finally:
        ws.close()


@app.get("/api/symbols")
def symbols():
    return jsonify({"ok": True, "symbols": feed.symbols})


@app.post("/api/session")
def create_session():
    try:
        data = request.get_json(silent=True) or {}
    except RecursionError:
        return failure("Invalid JSON", 400)
    if not isinstance(data, dict) or set(data) != {"device"}:
        return failure("Device only", 400)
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

    # Only the owning WebSocket thread writes. Superseded updates coalesce
    # per symbol, so one slow reader cannot block upstream polling.
    lock = threading.Lock()
    pending = {}

    def on_price(sym, data):
        with lock:
            pending[sym] = data

    feed.subscribe(on_price)
    try:
        for sym, data in feed.get_latest().items():
            try:
                ws.send(json.dumps({"type": "price", "symbol": sym, **data}))
            except Exception:
                return
        while True:
            with lock:
                batch = tuple(pending.items())
                pending.clear()
            for sym, data in batch:
                if not subscribed or sym in subscribed:
                    ws.send(json.dumps({"type": "price", "symbol": sym, **data}))
            raw = ws.receive(timeout=0.5)
            if raw is None:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if not isinstance(msg, dict):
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
        "reason": "تحليل الذكاء وصفي داخل التطبيق. لا توجد أوامر تداول سحابية",
        "cloudExecution": False,
    })


@app.errorhandler(413)
def too_large(_error):
    return failure("Request too large", 413)


@app.errorhandler(404)
def not_found(_error):
    return failure("Not found", 404)


# Some hosts preload the application in the Gunicorn master. Starting threads
# during module import leaves a snapshot in each child with no running thread.
_boot_lock = threading.Lock()
_worker_pid = None


@app.before_request
def start_worker_services():
    global _worker_pid
    pid = os.getpid()
    if _worker_pid == pid:
        return
    with _boot_lock:
        if _worker_pid == pid:
            return
        _worker_pid = pid
        if not app.testing and os.getenv("DO701_NO_PAPER_CLOCK") != "1":
            paper.start()
        advisor.check_on_boot()
        if len(os.getenv("MX16_SESSION_SECRET", "")) >= 32 and os.getenv("DO701_FEED_DISABLED") != "1":
            feed.start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid PORT")
    os.execv(sys.executable, [
        sys.executable, "-m", "gunicorn",
        "-k", "gthread",
        "--workers", "1", "--threads", "16",
        "--bind", f"0.0.0.0:{port}",
        "--timeout", "120",
        "app:app",
    ])

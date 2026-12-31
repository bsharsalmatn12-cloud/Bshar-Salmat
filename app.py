"""ASTRA MX 16. Strategy selection and availability, without broker accounts."""
from __future__ import annotations

import math
import sys
from control import initialize, panel, ROUTE
import os
import time
from datetime import datetime, timezone

from flask import Flask, jsonify, request


VERSION = "MX16-control-1.0"
STARTED = time.monotonic()
app = Flask(__name__, static_folder=None)
initialize()
app.register_blueprint(panel)
app.config["MAX_CONTENT_LENGTH"] = 8192


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def failure(message: str, code: int):
    return jsonify({"ok": False, "error": message}), code


@app.after_request
def public_headers(response):
    if request.path in ("/", "/health", "/status", "/sync-session", "/api/signal") or (
            request.path == ROUTE and request.method in ("GET", "HEAD")):
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS" if request.path == "/sync-session" else "GET, HEAD"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                                 "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Robots-Tag"] = "noindex"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/")
def home():
    return jsonify({
        "service": "ASTRA MX16 strategy control",
        "version": VERSION,
        "status": "running",
        "cloudExecution": False,
        "health": "/health", "admin": "/admin", "strategy": ROUTE,
    })


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "status": "ok",
        "version": VERSION,
        "priceFeed": "none",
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
        "priceFeed": "none",
        "sessionConnected": False,
    })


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
        "reason": "لا توجد أسعار أو جلسة تداول على الخادم",
        "cloudExecution": False,
    })


@app.errorhandler(413)
def too_large(_error):
    return failure("Request too large", 413)


@app.errorhandler(404)
def not_found(_error):
    return failure("Not found", 404)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid PORT")
    os.execv(sys.executable, [sys.executable, "-m", "gunicorn", "--bind", f"0.0.0.0:{port}",
                              "--workers", "1", "--threads", "4", "--timeout", "30", "app:app"])

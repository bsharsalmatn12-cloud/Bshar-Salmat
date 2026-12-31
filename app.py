"""Public, stateless health endpoint for the ASTRA Android app.

This process has no Quotex credentials, price feed, signal engine or order path.
It does not retain account preferences. Android remains the trading runtime.
"""
from __future__ import annotations

import math
import os
import time
from datetime import datetime, timezone

from flask import Flask, jsonify, request


VERSION = "MX14-health-2.0"
STARTED = time.monotonic()
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8192


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def failure(message: str, code: int):
    return jsonify({"ok": False, "error": message}), code


@app.after_request
def public_headers(response):
    # Every response is public and independent of the caller; no cookies.
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/")
def home():
    return jsonify({
        "service": "ASTRA MX14 health monitor",
        "version": VERSION,
        "status": "running",
        "cloudExecution": False,
        "health": "/health",
    })


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "status": "ok",
        "version": VERSION,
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
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"accountType", "amount", "scope"}:
        return failure("Only accountType, amount and scope are accepted", 400)
    if data["scope"] != "preferences-only" or data["accountType"] not in ("demo", "real"):
        return failure("Invalid preferences", 400)
    if isinstance(data["amount"], bool):
        return failure("Invalid amount", 400)
    try:
        amount = float(data["amount"])
    except (TypeError, ValueError):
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
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))

"""Single-service control plane. Only an enumerated strategy and its validity are shared."""
from contextlib import closing
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import time

from flask import Blueprint, current_app, jsonify, request, send_from_directory

panel = Blueprint("control", __name__)
ROUTE = "/api/v1/strategy"
PLANS = ("trend_break_psar", "qmoving", "real_breakout", "sum_reasons")
HOURS = (0, 1, 4, 12, 24)  # 0 keeps the selection until stopped.


def now_ms():
    return int(time.time() * 1000)


def database():
    root = Path(os.getenv("MX16_STATE_DIR") or "/tmp/astra-mx16")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return sqlite3.connect(root / "control.db", timeout=2)


def initialize():
    with closing(database()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS strategy(
                   id INTEGER PRIMARY KEY CHECK(id=1),
                   revision TEXT NOT NULL, plan TEXT NOT NULL,
                   expiry INTEGER NOT NULL, updated INTEGER NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO strategy VALUES(1,?,?,0,?)",
                   (secrets.token_hex(16), PLANS[0], now_ms()))


def available():
    key = os.getenv("MX16_ADMIN_KEY", "")
    return len(key) >= 32 and key.isascii() and key.isprintable() and key.strip() == key


def read(db):
    rev, plan, expiry, updated = db.execute(
        "SELECT revision,plan,expiry,updated FROM strategy WHERE id=1").fetchone()
    now = now_ms()
    if (not isinstance(rev, str) or len(rev) != 32 or any(c not in "0123456789abcdef" for c in rev)
            or plan not in PLANS or expiry < -1 or updated > now or expiry > updated + 86400000):
        raise sqlite3.DataError("Invalid control state")
    return dict(ok=True, schema=1, plan=plan, revision=rev, serverMs=now,
                paused=(0 <= expiry <= now) or not available(), expiresAt=expiry, updatedAt=updated,
                configured=available(), cloudExecution=False)


@panel.get("/admin")
def admin():
    return send_from_directory(current_app.root_path, "admin.html")


@panel.get("/panel.css")
def styles():
    return send_from_directory(current_app.root_path, "panel.css")


@panel.get("/panel.js")
def script():
    return send_from_directory(current_app.root_path, "panel.js")


@panel.get(ROUTE)
def settings():
    with closing(database()) as db:
        return jsonify(read(db))


def admin_error():
    if not available():
        return jsonify(ok=False, error="not_configured"), 503
    origin = request.headers.get("Origin")
    if origin and origin != "https://" + request.host and not (
            request.host.split(":")[0] in ("localhost", "127.0.0.1")
            and origin == "http://" + request.host):
        return jsonify(ok=False, error="origin"), 403
    expected = "Bearer " + os.environ["MX16_ADMIN_KEY"]
    if not hmac.compare_digest(request.headers.get("Authorization", "").encode("utf-8","replace"), expected.encode()):
        return jsonify(ok=False, error="unauthorized"), 401
    return None


@panel.post(ROUTE)
def update():
    error = admin_error()
    if error is not None:
        return error
    try:
        body = request.get_json(silent=True)
    except RecursionError:
        body = None
    if (not isinstance(body, dict) or set(body) != {"revision", "plan", "paused", "hours"}
            or body["plan"] not in PLANS or type(body["paused"]) is not bool
            or type(body["hours"]) is not int or body["hours"] not in HOURS
            or not isinstance(body["revision"], str)):
        return jsonify(ok=False, error="invalid_settings"), 400
    with closing(database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        state = read(db)
        if body["revision"] != state["revision"]:
            return jsonify(ok=False, error="refresh_required"), 409
        now = now_ms()
        expiry = 0 if body["paused"] else (-1 if not body["hours"] else now + body["hours"] * 3600000)
        db.execute("UPDATE strategy SET revision=?,plan=?,expiry=?,updated=? WHERE id=1",
                   (secrets.token_hex(16), body["plan"], expiry, now))
        updated = read(db)
    # Commit the transaction before waking the connected readers.
    from live_control import announce
    announce()
    return jsonify(updated)


@panel.errorhandler(sqlite3.Error)
def store_failure(_):
    return jsonify(ok=False, error="state_unavailable"), 503

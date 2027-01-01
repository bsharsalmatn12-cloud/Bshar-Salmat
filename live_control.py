"""Broadcast public revision notices. HTTPS remains authoritative for decisions."""
from contextlib import closing
import json
import sqlite3
import threading
import time

from flask import request
from simple_websocket import ConnectionClosed

from control import database, read

# Keep at least ten of the 16 Gunicorn request threads available to HTTP.
CAPACITY = 6
HEARTBEAT = 6
ACK_TIMEOUT = 4
_guard = threading.Lock()
_listeners = set()


def announce():
    # Each connection coalesces updates. A notice never carries a trade or account ID.
    with _guard:
        for flag in _listeners:
            flag.set()


def current():
    with closing(database()) as db:
        db.execute("PRAGMA busy_timeout=500")
        db.execute("PRAGMA query_only=1")
        return read(db)


def stream(ws):
    if request.query_string:
        ws.close(reason=1008, message="No parameters")
        return
    changed = threading.Event()
    with _guard:
        full = len(_listeners) >= CAPACITY
        if not full:
            _listeners.add(changed)
    if full:
        ws.close(reason=1013, message="Use HTTPS")
        return
    try:
        sequence = 0
        while ws.connected:
            changed.clear()
            state = current()
            sequence += 1
            wait = HEARTBEAT
            if not state["paused"] and state["expiresAt"] > 0:
                wait = min(wait, (state["expiresAt"] - state["serverMs"]) / 1000)
            until = time.monotonic() + wait
            ws.send(json.dumps({"v": 1, "seq": sequence, "revision": state["revision"],
                                "paused": state["paused"]}, separators=(",", ":")))
            # Use an exact ack instead of reflecting any client-supplied data.
            if ws.receive(timeout=ACK_TIMEOUT) != "ack:" + str(sequence):
                ws.close(reason=1008, message="Missing acknowledgement")
                return
            # Drain unexpected input promptly, and do not hold a thread after close.
            while not changed.is_set() and ws.connected:
                delta = until - time.monotonic()
                if delta <= 0:
                    break
                if ws.receive(timeout=min(delta, .2)) is not None:
                    ws.close(reason=1008, message="Unexpected message")
                    return
    except (ConnectionClosed, OSError):
        return
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        if ws.connected:
            ws.close(reason=1011, message="Control unavailable")
    finally:
        with _guard:
            _listeners.discard(changed)

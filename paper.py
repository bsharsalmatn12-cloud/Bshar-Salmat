"""DO701 single-owner paper lab. No broker transport, accounts or money."""
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time

from flask import Blueprint, jsonify, request
from control import PLANS, admin_error, database

api = Blueprint("paper", __name__, url_prefix="/api/v1/paper")
NODE = shutil.which("node")
ENGINE = Path(__file__).with_name("decisions.cjs")
SYMBOLS = {
    "EURUSD": (1.087, 5), "EURJPY": (162.5, 3), "USDDZD": (134.5, 3),
    "USDBDT": (118.2, 3), "USDPHP": (57.3, 3), "USDEGP": (49.2, 4),
    "USDMXN": (17.85, 5), "USDPKR": (278.0, 3), "USDARS": (985.4, 2),
    "USDCOP": (4120.5, 2), "USDIDR": (15850, 2), "USDINR": (83.45, 4),
    "USDNGN": (1520.3, 2), "USDZAR": (18.53, 5), "XAGUSD": (31.0, 3),
    "USDJPY": (149.5, 3),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS lab(
 id INTEGER PRIMARY KEY CHECK(id=1),rev INTEGER NOT NULL DEFAULT 0,
 token TEXT DEFAULT '',expires INTEGER DEFAULT 0,code TEXT DEFAULT '',
 deadline INTEGER DEFAULT 0,attempts INTEGER DEFAULT 0,
 running INTEGER DEFAULT 0,plan TEXT DEFAULT 'trend_break_psar',
 cap INTEGER DEFAULT 25,scanned INTEGER DEFAULT 0,
 signals TEXT DEFAULT '{}',pending TEXT DEFAULT '',message TEXT DEFAULT 'stopped',
 heartbeat INTEGER DEFAULT 0);
INSERT OR IGNORE INTO lab(id) VALUES(1);
CREATE TABLE IF NOT EXISTS simulations(
 minute INTEGER PRIMARY KEY, symbol TEXT NOT NULL,plan TEXT NOT NULL,
 direction TEXT NOT NULL CHECK(direction in ('CALL','PUT')), confidence INTEGER NOT NULL,
 entry REAL NOT NULL,expiry INTEGER NOT NULL,exit REAL,outcome TEXT);
CREATE INDEX IF NOT EXISTS sim_open ON simulations(expiry) WHERE outcome IS NULL;
"""
log = logging.getLogger("do701.paper")


@contextmanager
def transaction(write=True):
    db = database()
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def init():
    with transaction() as db:
        db.executescript(SCHEMA)


def load(db):
    return db.execute("SELECT * FROM lab WHERE id=1").fetchone()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def reset(db, message):
    # Invalidate all prepared decisions. Existing positions still settle.
    db.execute("""UPDATE lab SET rev=rev+1,running=0,pending='',scanned=0,
               signals='{}',message=?""", (message,))


def release(db):
    reset(db, "stopped")
    db.execute("UPDATE lab SET token='',expires=0,code='',deadline=0,attempts=0")


@lru_cache(maxsize=8192)
def path(symbol, minute):
    # A deterministic test waveform, isolated from all external price feeds.
    # Adjacent minutes share a boundary, including after a process restart.
    base, precision = SYMBOLS[symbol]
    phase = sum((i+1)*ord(ch) for i, ch in enumerate(symbol))
    def level(t):
        x = t + phase*41
        return (math.sin(x/2793)*8 + math.sin(x/357)*2 +
                math.cos(x/91) + math.sin(x/32)*.4 + math.cos(x/7)*.11)
    return tuple(round(base*(1+.00041*level(minute+i)), precision) for i in range(61))


def bars(symbol, now, size=121):
    end = now-now%60
    result = []
    for t in range(end-60*(size-1), end+1, 60):
        points = path(symbol, t)[:now-t+1]
        result.append(dict(time=t, open=points[0], high=max(points), low=min(points),
                           close=points[-1], closed=t < end, volume=len(points)-1))
    return result


def scan(plan, now):
    if not NODE:
        raise RuntimeError("node_unavailable")
    payload = dict(plan=plan, markets={s: bars(s, now) for s in SYMBOLS})
    run = subprocess.run([NODE, str(ENGINE)], input=json.dumps(payload, allow_nan=False),
                         text=True, capture_output=True, timeout=1.65, check=True,
                         env={"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8"})
    signals = json.loads(run.stdout)
    if not isinstance(signals, dict) or signals.keys() != SYMBOLS.keys():
        raise ValueError("bad_batch")
    for signal in signals.values():
        if (not isinstance(signal, dict) or signal.get("decision") not in ("CALL","PUT","WAIT")
                or type(signal.get("confidence")) is not int or not 0 <= signal["confidence"] <= 100
                or not isinstance(signal.get("reason"), str)):
            raise ValueError("bad_signal")
    return signals


def count(db, now):
    day = now-now%86400
    return db.execute("SELECT count(*) FROM simulations WHERE minute>=? AND minute<?",
                      (day, day+86400)).fetchone()[0]


def settle(db, now):
    for row in db.execute("SELECT * FROM simulations WHERE outcome IS NULL AND expiry<=?", (now,)).fetchall():
        end = path(row["symbol"], row["expiry"])[0]
        movement = (end-row["entry"])*(1 if row["direction"] == "CALL" else -1)
        outcome = "win" if movement > 0 else "loss" if movement < 0 else "flat"
        db.execute("UPDATE simulations SET exit=?,outcome=? WHERE minute=? AND outcome IS NULL",
                   (end, outcome, row["minute"]))


def enter(db, row, now):
    if not row["pending"]:
        return
    target = row["scanned"]
    if now < target:
        return
    reason = "missed"
    if now < target+2 and row["running"] and row["expires"] > now:
        if count(db, target) >= row["cap"]:
            reason = "limit"
        else:
            symbol = row["pending"]
            signal = json.loads(row["signals"])[symbol]
            duration = {"qmoving": 300-target%300, "real_breakout": 300,
                        "sum_reasons": 120}.get(row["plan"], signal.get("durationSec"))
            if duration not in (60,120,180,240,300):
                raise ValueError("invalid_duration")
            db.execute("""INSERT OR IGNORE INTO simulations
                (minute,symbol,plan,direction,confidence,entry,expiry) VALUES(?,?,?,?,?,?,?)""",
                (target, symbol, row["plan"], signal["decision"], signal["confidence"],
                 path(symbol, target)[now-target], target+duration))
            reason = "position"
    db.execute("UPDATE lab SET pending='',message=?", (reason,))


def tick(clock=time.time, analyze=scan):
    now = int(clock())
    with transaction() as db:
        row = load(db)
        settle(db, now)
        if row["token"] and row["expires"] <= now:
            release(db)
            return
        if not row["running"]:
            return
        if row["heartbeat"] != now:
            db.execute("UPDATE lab SET heartbeat=?", (now,))
        enter(db, row, now)
        second = now%60
        closed = row["plan"] == PLANS[0]
        if (closed and second >= 2) or (not closed and second != 54):
            return
        target = now-second+(0 if closed else 60)
        if target <= row["scanned"]:
            return
        db.execute("UPDATE lab SET scanned=?,pending='',signals='{}',message='scanning'", (target,))
        if count(db, target) >= row["cap"]:
            db.execute("UPDATE lab SET message='limit'")
            return
    # No DB lock across computation. A concurrent stop wins even if the scan finishes later.
    try:
        signals = analyze(row["plan"], now)
        candidates = [s for s,v in signals.items() if v["decision"] in ("CALL","PUT")
                      and v["confidence"] >= 70]
        winner = max(candidates, key=lambda s: signals[s]["confidence"], default="")
        message = "pending" if winner else "wait"
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, TypeError, KeyError):
        log.warning("Paper calculation unavailable")
        signals, winner, message = {}, "", "calculation"
    with transaction() as db:
        fresh = load(db)
        actual = int(clock())
        if (not fresh["running"] or fresh["rev"] != row["rev"] or fresh["scanned"] != target
                or fresh["expires"] <= actual):
            return
        if actual >= target+2 or actual < now:
            winner, message = "", "missed"
        db.execute("UPDATE lab SET pending=?,signals=?,message=?",
                   (winner,json.dumps(signals,ensure_ascii=False),message))
        enter(db,load(db),actual)


def loop():
    while True:
        try:
            tick()
        except Exception as exc:
            log.error("Paper tick failed: %s",type(exc).__name__)
        time.sleep(.20)


def start():
    threading.Thread(target=loop,daemon=True,name="paper-clock").start()


def error(code, status=400):
    return jsonify(ok=False,error=code),status


def linked(row):
    expected = row["token"]
    header = request.headers.get("Authorization","")
    return bool(expected and row["expires"] > int(time.time()) and header.startswith("Bearer ")
                and hmac.compare_digest(expected,digest(header[7:])))


def body():
    try:
        data = request.get_json(silent=True)
    except RecursionError:
        return {}
    return data if isinstance(data,dict) else {}


@api.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store"
    if request.endpoint != "paper.admin":
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "Authorization,Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "POST,GET,OPTIONS"
    return response


@api.errorhandler(sqlite3.Error)
def offline(_):
    return error("storage",503)


@api.post("/admin")
def admin():
    problem = admin_error()
    if problem is not None:
        return problem
    data = body()
    with transaction() as db:
        if data == {"action":"revoke"}:
            release(db)
            return jsonify(ok=True)
        if data != {"action":"issue"}:
            return error("invalid")
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(12))
        deadline = int(time.time())+180
        db.execute("UPDATE lab SET code=?,deadline=?,attempts=0",(digest(code),deadline))
        return jsonify(ok=True,code=code,expires=deadline)


@api.post("/pair")
def pair():
    data = body()
    code = data.get("code")
    if set(data)!={"code"} or not isinstance(code,str) or len(code)!=12 or not code.isascii():
        return error("code",401)
    with transaction() as db:
        row = load(db)
        now = int(time.time())
        if not row["code"] or row["deadline"]<=now or row["attempts"]>=8:
            return error("code",401)
        if not hmac.compare_digest(row["code"],digest(code.upper())):
            db.execute("UPDATE lab SET attempts=attempts+1")
            return error("code",401)
        release(db)
        token = secrets.token_urlsafe(32)
        db.execute("UPDATE lab SET token=?,expires=?",(digest(token),now+7*86400))
        return jsonify(ok=True,token=token,mode="simulation")


@api.post("/command")
def command():
    data = body()
    with transaction() as db:
        row = load(db)
        if not linked(row):
            return error("link",401)
        action = data.get("action")
        if action=="stop" and len(data)==1:
            reset(db,"stopped")
        elif action in ("settings","start"):
            if type(data.get("rev")) is not int or data["rev"]!=row["rev"]:
                return error("conflict",409)
            if action=="settings" and set(data)=={"action","rev","plan","cap"}:
                if data["plan"] not in PLANS or type(data["cap"]) is not int or not 1<=data["cap"]<=100:
                    return error("settings")
                reset(db,"stopped")
                db.execute("UPDATE lab SET plan=?,cap=?",(data["plan"],data["cap"]))
            elif action=="start" and len(data)==2 and not row["running"]:
                if not NODE or not ENGINE.is_file():
                    return error("engine",503)
                reset(db,"ready")
                db.execute("UPDATE lab SET running=1,heartbeat=0")
            else:
                return error("invalid")
        else:
            return error("invalid")
        state = load(db)
        return jsonify(ok=True,running=bool(state["running"]),rev=state["rev"],mode="simulation")


@api.get("/state")
def snapshot():
    symbol = request.args.get("symbol","EURUSD")
    before = request.args.get("before",2**51,type=int)
    if symbol not in SYMBOLS or not 0 < before <= 2**51:
        return error("query")
    with transaction(False) as db:
        row = load(db)
        if not linked(row):
            return error("link",401)
        now = int(time.time())
        history = [dict(r) for r in db.execute(
            "SELECT * FROM simulations WHERE minute<? ORDER BY minute DESC LIMIT 51",(before,))]
        stats = {r[0]:r[1] for r in db.execute("SELECT outcome,count(*) FROM simulations GROUP BY outcome") if r[0]}
        daily = count(db,now)
    signals = json.loads(row["signals"])
    selected = signals.get(symbol,{})
    chart = {k:selected[k] for k in ("indicators","overlay","closedAt","trendline") if k in selected}
    summary = {s:{k:v for k,v in data.items() if k in ("confidence","decision","reason","durationSec")}
               for s,data in signals.items()}
    return jsonify(ok=True,mode="simulation",serverTime=now,running=bool(row["running"]),
        healthy=0<=now-row["heartbeat"]<=4,rev=row["rev"],plan=row["plan"],cap=row["cap"],
        today=daily,scanned=row["scanned"],pending=row["pending"],message=row["message"],
        signals=summary,chart=chart,stats=stats,history=history[:50],more=len(history)>50,
        symbol=symbol,precision=SYMBOLS[symbol][1],rows=bars(symbol,now,35),
        prices={s:bars(s,now,1)[0]["close"] for s in SYMBOLS},expires=row["expires"])

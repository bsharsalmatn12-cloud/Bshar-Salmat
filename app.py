"""ASTRA MX16 VIP · Phone Bridge Receiver + 35-Candle OTC + Experiential AI."""
from __future__ import annotations

import encodings.idna
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone

from flask import Flask, Response, jsonify, request
from flask_sock import Sock

from control import initialize, panel
import sessions
from price_feed import feed

VERSION = "MX16-BRIDGE-VIP-4.0"
STARTED = time.monotonic()

app = Flask(__name__, static_folder=None)
initialize()
app.register_blueprint(panel)
app.config["MAX_CONTENT_LENGTH"] = 131072
sock = Sock(app)

OTC_ASSETS = [
    {"symbol": "USDEGP_otc", "name": "USD/EGP", "flag": "🇪🇬"},
    {"symbol": "USDARS_otc", "name": "USD/ARS", "flag": "🇦🇷"},
    {"symbol": "USDBDT_otc", "name": "USD/BDT", "flag": "🇧🇩"},
    {"symbol": "USDNGN_otc", "name": "USD/NGN", "flag": "🇳🇬"},
    {"symbol": "USDJPY_otc", "name": "USD/JPY", "flag": "🇯🇵"},
    {"symbol": "USDMXN_otc", "name": "USD/MXN", "flag": "🇲🇽"},
    {"symbol": "EURJPY_otc", "name": "EUR/JPY", "flag": "🇪🇺"},
    {"symbol": "USDIDR_otc", "name": "USD/IDR", "flag": "🇮🇩"},
    {"symbol": "USDCOP_otc", "name": "USD/COP", "flag": "🇨🇴"},
    {"symbol": "USDDZD_otc", "name": "USD/DZD", "flag": "🇩🇿"},
    {"symbol": "XAGUSD_otc", "name": "Silver",  "flag": "🥈"},
    {"symbol": "USDINR_otc", "name": "USD/INR", "flag": "🇮🇳"},
    {"symbol": "USDPHP_otc", "name": "USD/PHP", "flag": "🇵🇭"},
    {"symbol": "EURUSD_otc", "name": "EUR/USD", "flag": "🇪🇺"},
    {"symbol": "USDPKR_otc", "name": "USD/PKR", "flag": "🇵🇰"},
    {"symbol": "USDZAR_otc", "name": "USD/ZAR", "flag": "🇿🇦"},
]
SYMBOL_TO_NAME = {a["symbol"]: f"{a['name']} (OTC)" for a in OTC_ASSETS}
ASSET_SYMBOLS = [a["symbol"] for a in OTC_ASSETS]

otc_lock = threading.Lock()
otc_state = {
    "connected": False,
    "authenticated": False,
    "last_bridge_ping": 0.0,
    "ticks_count": 0,
    "balances": {"demo": None, "live": None},
    "prices": dict(),
    "candles_1m": {s: deque(maxlen=40) for s in ASSET_SYMBOLS},
    "latest_ai": {
        "updated_at": None,
        "pairs_analyzed": 0,
        "signals": list(),
        "raw_note": None,
        "error": None,
    },
}

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S UTC")

def _call_ai(prompt: str) -> str:
    key = os.environ.get("XPL_API_KEY", "").strip()
    if not key:
        raise RuntimeError("XPL_API_KEY غير مضاف في Render")
    host = ".".join(["api", "experientiallabs", "ai"])
    url = f"https://{host}/v1/chat/completions"
    payload = json.dumps({
        "model": "deepseek-flash-latest",
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return body["choices"][0]["message"]["content"]
def run_ai_scan():
    snapshot = dict()
    with otc_lock:
        for sym, dq in otc_state["candles_1m"].items():
            if len(dq) >= 5:
                snapshot[SYMBOL_TO_NAME[sym]] = [[c["o"], c["h"], c["l"], c["c"]] for c in list(dq)[-35:]]
    if not snapshot:
        return {"ok": False, "error": "بانتظار وصول الـ 35 شمعة من جسر الهاتف (Termux)"}

    prompt = (
        "أنت خبير تحليل فني للخيارات الثنائية (OTC) على فريم 1 دقيقة و 5 دقائق.\n"
        "البيانات التالية هي آخر 35 شمعة [Open, High, Low, Close] لكل زوج مرتبة من الأقدم للأحدث.\n"
        "استراتيجيتك: دمج كسر خطوط الاتجاه (Trendline Breakout) + Parabolic SAR + زخم الشموع وتصفية التذبذب.\n"
        "أرجع النتيجة بصيغة JSON فقط بدون أي نص خارجي بهذا الشكل الدقيق:\n"
        '{"signals": [{"pair": "EUR/USD (OTC)", "timeframe": "1m", "action": "CALL", "confidence": 91, "reason": "اختراق مقاومة مع زخم صاعد"}]}\n'
        "اختر أقوى الصفقات فقط (ثقة 85% فأعلى).\n\n"
        f"الشموع:\n{json.dumps(snapshot, ensure_ascii=False)}"
    )
    raw = _call_ai(prompt)
    clean = raw.strip()
    if clean.startswith("```"):
        clean = clean.strip("`").replace("json", "", 1).strip()
    signals_list = list()
    raw_note = None
    try:
        parsed = json.loads(clean)
        signals_list = parsed.get("signals", list())
    except Exception:
        raw_note = raw

    with otc_lock:
        otc_state["latest_ai"] = {
            "updated_at": utc_now(),
            "pairs_analyzed": len(snapshot),
            "signals": signals_list,
            "raw_note": raw_note,
            "error": None,
        }
    return {"ok": True, "data": otc_state["latest_ai"]}

def _auto_ai_loop():
    while True:
        time.sleep(60)
        with otc_lock:
            is_live = (time.time() - otc_state["last_bridge_ping"]) < 30
        if is_live:
            try:
                run_ai_scan()
            except Exception as e:
                with otc_lock:
                    otc_state["latest_ai"]["error"] = str(e)
                    otc_state["latest_ai"]["updated_at"] = utc_now()

@app.get("/")
def dashboard():
    return Response(VIP_HTML, mimetype="text/html")

@app.get("/health")
def health():
    return jsonify({"ok": True, "status": "ok", "version": VERSION, "uptimeSec": round(time.monotonic() - STARTED, 2)})

@app.post("/api/bridge-push")
def api_bridge_push():
    data = request.get_json(silent=True) or dict()
    candles_map = data.get("candles", dict())
    prices_map = data.get("prices", dict())
    with otc_lock:
        otc_state["connected"] = bool(data.get("connected", True))
        otc_state["authenticated"] = bool(data.get("authenticated", True))
        otc_state["last_bridge_ping"] = time.time()
        otc_state["ticks_count"] += int(data.get("ticks_delta", 1))
        if "demo_bal" in data and data["demo_bal"] is not None:
            otc_state["balances"]["demo"] = data["demo_bal"]
        if "live_bal" in data and data["live_bal"] is not None:
            otc_state["balances"]["live"] = data["live_bal"]
        for sym, p in prices_map.items():
            if sym in SYMBOL_TO_NAME:
                prev = otc_state["prices"].get(sym, dict()).get("price", p)
                d = "up" if p > prev else ("down" if p < prev else "flat")
                otc_state["prices"][sym] = {"price": p, "dir": d, "t": time.time()}
        for sym, clist in candles_map.items():
            if sym in SYMBOL_TO_NAME and isinstance(clist, list) and clist:
                dq = otc_state["candles_1m"][sym]
                dq.clear()
                dq.extend(clist[-35:])
    return jsonify({"ok": True})

@app.get("/api/vip-state")
def api_vip_state():
    with otc_lock:
        bridge_online = (time.time() - otc_state["last_bridge_ping"]) < 20
        assets_data = list()
        for a in OTC_ASSETS:
            sym = a["symbol"]
            p_info = otc_state["prices"].get(sym, dict())
            c_len = len(otc_state["candles_1m"][sym])
            assets_data.append({
                "symbol": sym,
                "name": a["name"],
                "flag": a["flag"],
                "price": p_info.get("price"),
                "dir": p_info.get("dir", "flat"),
                "candles": c_len,
            })
        return jsonify({
            "bridge_online": bridge_online,
            "connected": otc_state["connected"] and bridge_online,
            "authenticated": otc_state["authenticated"] and bridge_online,
            "ticks": otc_state["ticks_count"],
            "balances": otc_state["balances"],
            "assets": assets_data,
            "ai": otc_state["latest_ai"],
        })

@app.post("/api/analyze-now")
def api_analyze_now():
    try:
        return jsonify(run_ai_scan())
    except Exception as e:
        with otc_lock:
            otc_state["latest_ai"]["error"] = str(e)
        return jsonify({"ok": False, "error": str(e)}), 500
import json, ssl, time, threading, urllib.request
from collections import deque
import websocket

RENDER_URL = "https://" + "https://onrender.com" + "/api/bridge-push"
SSID = "ضع_مفتاح_SSID_هنا"

ASSETS = [
    "USDEGP_otc", "USDARS_otc", "USDBDT_otc", "USDNGN_otc",
    "USDJPY_otc", "USDMXN_otc", "EURJPY_otc", "USDIDR_otc",
    "USDCOP_otc", "USDDZD_otc", "XAGUSD_otc", "USDINR_otc",
    "USDPHP_otc", "EURUSD_otc", "USDPKR_otc", "USDZAR_otc"
]
candles = {s: deque(maxlen=35) for s in ASSETS}
prices = dict()
auth_ok = False
ticks_delta = 0

def strip_prefix(t):
    for i, c in enumerate(t):
        if c in "[{": return t[i:]
    return t

def on_message(ws, msg):
    global auth_ok, ticks_delta
    if isinstance(msg, bytes):
        try:
            d = json.loads(strip_prefix(msg.decode("utf-8", errors="ignore")))
            if isinstance(d, dict) and d.get("asset") in candles:
                raw = d.get("candles") or d.get("history") or list()
                for c in raw[-35:]:
                    if len(c) >= 5:
                        candles[d["asset"]].append({"t": int(c[0]), "o": float(c[1]), "c": float(c[2]), "h": float(c[3]), "l": float(c[4])})
                print(f"✅ تم سحب {len(candles[d['asset']])} شمعة لـ {d['asset']}")
            elif isinstance(d, list):
                items = d if (d and isinstance(d[0], list)) else [d]
                for it in items:
                    if len(it) >= 3 and it[0] in candles:
                        sym, ts, pr = it[0], float(it[1]), float(it[2])
                        prices[sym] = pr
                        ticks_delta += 1
                        b = int(ts // 60) * 60
                        dq = candles[sym]
                        if not dq or dq[-1]["t"] != b:
                            dq.append({"t": b, "o": pr, "h": pr, "l": pr, "c": pr})
                        else:
                            dq[-1]["h"] = max(dq[-1]["h"], pr)
                            dq[-1]["l"] = min(dq[-1]["l"], pr)
                            dq[-1]["c"] = pr
        except Exception:
            pass
        return
    if msg == "2":
        ws.send("3")
    elif msg.startswith("40"):
        ws.send("42" + json.dumps(["authorization", {"session": SSID, "isDemo": 1, "tournamentId": 0}]))
    elif "s_authorization" in msg or "successauth" in msg:
        auth_ok = True
        print("🟢 تم تسجيل الدخول في Quotex بنجاح! جاري سحب الـ 35 شمعة...")
        now_ts = int(time.time())
        for s in ASSETS:
            ws.send("42" + json.dumps(["history/list/v2", {"asset": s, "period": 60, "time": now_ts, "offset": 2100}]))
            time.sleep(0.04)
            ws.send("42" + json.dumps(["quotes/stream", [s]]))
            time.sleep(0.03)

def push_loop():
    global ticks_delta
    while True:
        time.sleep(4)
        if not auth_ok:
            continue
        try:
            body = json.dumps({
                "connected": True, "authenticated": True,
                "ticks_delta": ticks_delta, "prices": prices,
                "candles": {k: list(v) for k, v in candles.items() if v}
            }).encode("utf-8")
            ticks_delta = 0
            req = urllib.request.Request(RENDER_URL, data=body, headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=10)
        except Exception as e:
            print("⚠️ خطأ إرسال للوحة:", e)

threading.Thread(target=push_loop, daemon=True).start()
host = ".".join(["ws2", "quotex", "com"])
ws = websocket.WebSocketApp(
    f"wss://{host}/socket.io/?EIO=4&transport=websocket",
    on_message=on_message,
    header=["Origin: https://quotex.io", "User-Agent: Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"]
)
ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})

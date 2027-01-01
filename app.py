"""ASTRA MX 16 + Quotex 35-Candle History + Live OTC Feed + AI Analyzer."""
from __future__ import annotations

import encodings.idna
import json
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone

import websocket
from flask import Flask, jsonify, request
from flask_sock import Sock

from control import initialize, panel, ROUTE
import sessions
from price_feed import feed

VERSION = "MX16-OTC-AI-2.2"
STARTED = time.monotonic()

app = Flask(__name__, static_folder=None)
initialize()
app.register_blueprint(panel)
app.config["MAX_CONTENT_LENGTH"] = 16384
sock = Sock(app)

OTC_ASSETS = [
    {"symbol": "USDEGP_otc", "name": "USD/EGP (OTC)"},
    {"symbol": "USDARS_otc", "name": "USD/ARS (OTC)"},
    {"symbol": "USDBDT_otc", "name": "USD/BDT (OTC)"},
    {"symbol": "USDNGN_otc", "name": "USD/NGN (OTC)"},
    {"symbol": "USDJPY_otc", "name": "USD/JPY (OTC)"},
    {"symbol": "USDMXN_otc", "name": "USD/MXN (OTC)"},
    {"symbol": "EURJPY_otc", "name": "EUR/JPY (OTC)"},
    {"symbol": "USDIDR_otc", "name": "USD/IDR (OTC)"},
    {"symbol": "USDCOP_otc", "name": "USD/COP (OTC)"},
    {"symbol": "USDDZD_otc", "name": "USD/DZD (OTC)"},
    {"symbol": "XAGUSD_otc", "name": "Silver (OTC)"},
    {"symbol": "USDINR_otc", "name": "USD/INR (OTC)"},
    {"symbol": "USDPHP_otc", "name": "USD/PHP (OTC)"},
    {"symbol": "EURUSD_otc", "name": "EUR/USD (OTC)"},
    {"symbol": "USDPKR_otc", "name": "USD/PKR (OTC)"},
    {"symbol": "USDZAR_otc", "name": "USD/ZAR (OTC)"},
]
SYMBOL_TO_NAME = {a["symbol"]: a["name"] for a in OTC_ASSETS}
ASSET_SYMBOLS = [a["symbol"] for a in OTC_ASSETS]

otc_lock = threading.Lock()
otc_state = {
    "connected": False,
    "authenticated": False,
    "ticks_count": 0,
    "history_loaded": {},
    "prices": {},
    "candles_1m": {s: deque(maxlen=40) for s in ASSET_SYMBOLS},
    "latest_ai_signals": {
        "updated_at": None,
        "signals": [],
        "error": None,
    },
}

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

def failure(message: str, code: int):
    return jsonify({"ok": False, "error": message}), code

class QuotexOTCCollector:
    def __init__(self):
        host = ".".join(["ws2", "quotex", "com"])
        self.wss_url = f"wss://{host}/socket.io/?EIO=4&transport=websocket"
        self.ssid = os.environ.get("QUOTEX_SSID", "o06OwHlhBswgQ0so6ZNgtpaI1cEtyteV9ofH6hi1").strip()
        self.ws = None
        self.running = False
    @staticmethod
    def _strip_prefix(text: str) -> str:
        for i, ch in enumerate(text):
            if ch in "[{":
                return text[i:]
        return text

    def _load_historical_candles(self, data: dict):
        asset = data.get("asset")
        if not asset or asset not in SYMBOL_TO_NAME:
            return
        raw_candles = data.get("candles") or data.get("history") or []
        if not isinstance(raw_candles, list) or not raw_candles:
            return

        parsed = []
        if isinstance(raw_candles[0], list) and len(raw_candles[0]) >= 5:
            for c in raw_candles[-35:]:
                try:
                    parsed.append({
                        "t": int(float(c[0])),
                        "o": float(c[1]),
                        "c": float(c[2]),
                        "h": float(c[3]),
                        "l": float(c[4]),
                    })
                except (ValueError, TypeError):
                    continue
        elif isinstance(raw_candles[0], list) and len(raw_candles[0]) >= 2:
            buckets = {}
            for entry in raw_candles:
                try:
                    ts = float(entry[0])
                    price = float(entry[1])
                except (ValueError, TypeError):
                    continue
                b = int(ts // 60) * 60
                if b not in buckets:
                    buckets[b] = {"t": b, "o": price, "h": price, "l": price, "c": price}
                else:
                    if price > buckets[b]["h"]:
                        buckets[b]["h"] = price
                    if price < buckets[b]["l"]:
                        buckets[b]["l"] = price
                    buckets[b]["c"] = price
            parsed = [buckets[k] for k in sorted(buckets.keys())][-35:]

        if parsed:
            with otc_lock:
                dq = otc_state["candles_1m"][asset]
                dq.clear()
                for candle in parsed:
                    dq.append(candle)
                otc_state["history_loaded"][SYMBOL_TO_NAME[asset]] = len(dq)

    def _record_tick(self, symbol: str, ts: float, price: float):
        bucket = int(ts // 60) * 60
        with otc_lock:
            otc_state["prices"][symbol] = {"price": price, "t": time.time()}
            otc_state["ticks_count"] += 1
            candles = otc_state["candles_1m"][symbol]
            if not candles or candles[-1]["t"] != bucket:
                candles.append({"t": bucket, "o": price, "h": price, "l": price, "c": price})
            else:
                c = candles[-1]
                if price > c["h"]:
                    c["h"] = price
                if price < c["l"]:
                    c["l"] = price
                c["c"] = price

    def _process_tick(self, tick):
        if not isinstance(tick, list) or len(tick) < 3:
            return
        asset = tick[0]
        if not isinstance(asset, str) or asset not in SYMBOL_TO_NAME:
            return
        try:
            ts = float(tick[1])
            price = float(tick[2])
        except (ValueError, TypeError):
            return
        self._record_tick(asset, ts, price)

    def _on_open(self, ws):
        with otc_lock:
            otc_state["connected"] = True

    def _on_close(self, ws, code, msg):
        with otc_lock:
            otc_state["connected"] = False
            otc_state["authenticated"] = False

    def _request_history_and_stream(self, ws):
        now_ts = int(time.time())
        for sym in ASSET_SYMBOLS:
            hist_req = ["history/list/v2", {"asset": sym, "period": 60, "time": now_ts, "offset": 2100}]
            ws.send("42" + json.dumps(hist_req))
            time.sleep(0.04)
            ws.send("42" + json.dumps(["quotes/stream", [sym]]))
            time.sleep(0.03)

    def _on_message(self, ws, message):
        if not message:
            return
        if isinstance(message, bytes):
            text = message.decode("utf-8", errors="ignore")
            clean = self._strip_prefix(text)
            try:
                data = json.loads(clean)
                if isinstance(data, dict) and "asset" in data and ("candles" in data or "history" in data):
                    self._load_historical_candles(data)
                elif isinstance(data, list):
                    if data and isinstance(data[0], list):
                        for item in data:
                            self._process_tick(item)
                    else:
                        self._process_tick(data)
            except Exception:
                pass
            return

        if message == "2":
            ws.send("3")
            return
        if message == "40" or message.startswith("40{"):
            auth = ["authorization", {"session": self.ssid, "isDemo": 1, "tournamentId": 0}]
            ws.send("42" + json.dumps(auth, ensure_ascii=False))
            return
        if message.startswith("42"):
            try:
                payload = json.loads(message[2:])
                if isinstance(payload, list) and payload:
                    event = payload[0]
                    data = payload[1] if len(payload) > 1 else None
                    if event in ("successauth", "s_authorization"):
                        with otc_lock:
                            otc_state["authenticated"] = True
                        threading.Thread(target=self._request_history_and_stream, args=(ws,), daemon=True).start()
                    elif event in ("s_history/list/v2", "history/list/v2") and isinstance(data, dict):
                        self._load_historical_candles(data)
            except Exception:
                pass

    def start(self):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._run_loop, daemon=True).start()

    def _run_loop(self):
        while self.running:
            try:
                self.ws = websocket.WebSocketApp(
                    self.wss_url,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_close=self._on_close,
                    header=[
                        "Origin: https://quotex.io",
                        "User-Agent: Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
                    ],
                )
                def ping_loop():
                    while self.running:
                        time.sleep(25)
                        try:
                            if self.ws and self.ws.sock and self.ws.sock.connected:
                                self.ws.send("2")
                        except Exception:
                            pass
                threading.Thread(target=ping_loop, daemon=True).start()
                self.ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
            except Exception:
                pass
            time.sleep(5)

collector = QuotexOTCCollector()
def _call_experiential(prompt: str, model: str = "deepseek-flash-latest") -> str:
    key = os.environ.get("XPL_API_KEY", "").strip()
    if not key:
        raise RuntimeError("XPL_API_KEY غير موجود في إعدادات السيرفر")

    host = ".".join(["api", "experientiallabs", "ai"])
    url = f"https://{host}/v1/chat/completions"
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

def _build_market_snapshot() -> dict:
    snapshot = {}
    with otc_lock:
        for sym, dq in otc_state["candles_1m"].items():
            if len(dq) >= 10:
                candles_list = list(dq)[-35:]
                snapshot[SYMBOL_TO_NAME[sym]] = [
                    [c["o"], c["h"], c["l"], c["c"]] for c in candles_list
                ]
    return snapshot

def _run_ai_analysis_once():
    snapshot = _build_market_snapshot()
    if not snapshot:
        return {"status": "waiting_for_candles", "message": "بانتظار سحب الـ 35 شمعة من Quotex"}

    prompt = (
        "أنت محلل فني محترف للخيارات الثنائية (OTC) على فريم 1 دقيقة و 5 دقائق.\n"
        "لديك مصفوفة آخر 35 شمعة [Open, High, Low, Close] لكل زوج مرتبة من الأقدم للأحدث.\n"
        "استراتيجيتك: تحليل الهيكل السعري وكسر خطوط الاتجاه + Parabolic SAR + زخم الشموع وتصفية التذبذب.\n"
        "حلل الأزواج وأرجع النتيجة بصيغة JSON صالحة فقط بدون أي نص خارجي:\n"
        '{"signals": [{"pair": "EUR/USD (OTC)", "timeframe": "1m أو 5m", "action": "CALL أو PUT", "confidence": 89, "reason": "سبب مختصر"}]} \n'
        "اختر فقط أقوى الفرص التي تتجاوز ثقتها 85%.\n\n"
        f"بيانات الـ 35 شمعة:\n{json.dumps(snapshot, ensure_ascii=False)}"
    )

    raw = _call_experiential(prompt, model="deepseek-flash-latest")
    clean = raw.strip()
    if clean.startswith("```"):
        clean = clean.strip("`").replace("json", "", 1).strip()
    try:
        parsed = json.loads(clean)
    except Exception:
        parsed = {"raw_reply": raw}

    with otc_lock:
        otc_state["latest_ai_signals"] = {
            "updated_at": utc_now(),
            "pairs_analyzed": len(snapshot),
            "candles_per_pair": 35,
            "result": parsed,
            "error": None,
        }
    return otc_state["latest_ai_signals"]

def _ai_background_worker():
    time.sleep(10)
    while True:
        try:
            _run_ai_analysis_once()
        except Exception as e:
            with otc_lock:
                otc_state["latest_ai_signals"]["error"] = str(e)
                otc_state["latest_ai_signals"]["updated_at"] = utc_now()
        time.sleep(60)

@app.after_request
def public_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/")
def home():
    with otc_lock:
        otc_status = {
            "wsConnected": otc_state["connected"],
            "authenticated": otc_state["authenticated"],
            "ticksReceived": otc_state["ticks_count"],
            "candlesCountPerPair": {SYMBOL_TO_NAME[k]: len(v) for k, v in otc_state["candles_1m"].items()},
        }
    return jsonify({
        "service": "ASTRA MX16 + Quotex 35-Candle OTC + AI",
        "version": VERSION,
        "status": "running",
        "otcFeed": otc_status,
        "endpoints": {
            "health": "/health",
            "testAi": "/test-ai",
            "otcPrices": "/api/otc-prices",
            "otcSignals": "/api/otc-signals",
            "analyzeNow": "/api/analyze-now",
            "askAi": "/api/ai",
        },
    })

@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "status": "ok",
        "version": VERSION,
        "uptimeSec": round(time.monotonic() - STARTED, 3),
        "serverTime": utc_now(),
    })

@app.get("/api/otc-prices")
def api_otc_prices():
    with otc_lock:
        return jsonify({
            "ok": True,
            "connected": otc_state["connected"],
            "authenticated": otc_state["authenticated"],
            "ticks": otc_state["ticks_count"],
            "candlesReady": {SYMBOL_TO_NAME[k]: len(v) for k, v in otc_state["candles_1m"].items()},
            "prices": otc_state["prices"],
        })

@app.get("/api/otc-signals")
def api_otc_signals():
    with otc_lock:
        return jsonify({"ok": True, "data": otc_state["latest_ai_signals"]})

@app.get("/api/analyze-now")
def api_analyze_now():
    try:
        res = _run_ai_analysis_once()
        return jsonify({"ok": True, "data": res})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.get("/test-ai")
def test_ai():
    try:
        reply = _call_experiential("قل: الاتصال ناجح!")
        return jsonify({"ok": True, "version": VERSION, "reply": reply})
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return jsonify({"ok": False, "version": VERSION, "status": e.code, "raw_response": err_body[:300]}), 500
    except Exception as e:
        return jsonify({"ok": False, "version": VERSION, "error": str(e)}), 500

@app.route("/api/ai", methods=["POST", "OPTIONS"])
def ask_ai():
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return failure("prompt required", 400)
    try:
        reply = _call_experiential(prompt.strip(), model=data.get("model", "deepseek-flash-latest"))
        return jsonify({"ok": True, "reply": reply})
    except Exception as e:
        return failure(str(e), 500)

@app.get("/status")
def status():
    return jsonify({"ok": True, "online": True, "status": "running", "serverTime": utc_now()})

@app.get("/api/symbols")
def symbols():
    return jsonify({"ok": True, "symbols": ASSET_SYMBOLS})

@app.post("/api/session")
def create_session():
    data = request.get_json(silent=True) or {}
    device = data.get("device")
    if not isinstance(device, str) or not device or len(device) > 128:
        return failure("device required", 400)
    token = sessions.issue(device)
    return jsonify({"ok": True, "token": token, "ttlSec": sessions.TOKEN_TTL})

@app.get("/api/signal")
def signal():
    with otc_lock:
        return jsonify({"ok": True, "aiSignals": otc_state["latest_ai_signals"]})

@app.errorhandler(404)
def not_found(_error):
    return failure("Not found", 404)

def startup():
    feed.start()
    collector.start()
    threading.Thread(target=_ai_background_worker, daemon=True).start()

startup()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    os.execv(sys.executable, [
        sys.executable, "-m", "gunicorn",
        "-k", "gthread",
        "--threads", "16",
        "--bind", f"0.0.0.0:{port}",
        "--timeout", "120",
        "app:app",
    ])

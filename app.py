"""ASTRA MX16 VIP · Quotex Live Injector + 35-Candle OTC + Experiential AI."""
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
from flask import Flask, Response, jsonify, request
from flask_sock import Sock

from control import initialize, panel
import sessions
from price_feed import feed

VERSION = "MX16-TITANIUM-VIP-3.0"
STARTED = time.monotonic()

app = Flask(__name__, static_folder=None)
initialize()
app.register_blueprint(panel)
app.config["MAX_CONTENT_LENGTH"] = 32768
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
    "ssid": os.environ.get("QUOTEX_SSID", "").strip(),
    "is_demo": 1,
    "connected": False,
    "authenticated": False,
    "last_error": None,
    "ticks_count": 0,
    "balances": {"demo": None, "live": None},
    "prices": {},
    "candles_1m": {s: deque(maxlen=40) for s in ASSET_SYMBOLS},
    "latest_ai": {
        "updated_at": None,
        "pairs_analyzed": 0,
        "signals": [],
        "raw_note": None,
        "error": None,
    },
}

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S UTC")

class QuotexLiveEngine:
    def __init__(self):
        host = ".".join(["ws2", "quotex", "com"])
        self.wss_url = f"wss://{host}/socket.io/?EIO=4&transport=websocket"
        self.ws = None
        self.running = False
        self.reconnect_flag = False

    @staticmethod
    def _strip_prefix(text: str) -> str:
        for i, ch in enumerate(text):
            if ch in "[{":
                return text[i:]
        return text

    def inject_ssid(self, new_ssid: str, is_demo: int = 1):
        clean_ssid = new_ssid.strip()
        # استخراج قيمة الجلسة تلقائياً إذا لصق المستخدم الكوكي أو نص الـ authorization كاملاً
        if '"session"' in clean_ssid:
            try:
                part = clean_ssid.split('"session"')[1].split(":")[1].strip()
                clean_ssid = part.strip('"{}[] ').split('"')[0]
            except Exception:
                pass
        with otc_lock:
            otc_state["ssid"] = clean_ssid
            otc_state["is_demo"] = int(is_demo)
            otc_state["authenticated"] = False
            otc_state["last_error"] = None
            for s in ASSET_SYMBOLS:
                otc_state["candles_1m"][s].clear()
        self.reconnect_flag = True
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        if not self.running:
            self.start()

    def disconnect(self):
        self.running = False
        with otc_lock:
            otc_state["connected"] = False
            otc_state["authenticated"] = False
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass

    def _load_history(self, data: dict):
        asset = data.get("asset")
        if not asset or asset not in SYMBOL_TO_NAME:
            return
        raw = data.get("candles") or data.get("history") or []
        if not isinstance(raw, list) or not raw:
            return

        parsed = []
        if isinstance(raw[0], list) and len(raw[0]) >= 5:
            for c in raw[-35:]:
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
        elif isinstance(raw[0], list) and len(raw[0]) >= 2:
            buckets = {}
            for entry in raw:
                try:
                    ts, price = float(entry[0]), float(entry[1])
                except (ValueError, TypeError):
                    continue
                b = int(ts // 60) * 60
                if b not in buckets:
                    buckets[b] = {"t": b, "o": price, "h": price, "l": price, "c": price}
                else:
                    buckets[b]["h"] = max(buckets[b]["h"], price)
                    buckets[b]["l"] = min(buckets[b]["l"], price)
                    buckets[b]["c"] = price
            parsed = [buckets[k] for k in sorted(buckets.keys())][-35:]

        if parsed:
            with otc_lock:
                dq = otc_state["candles_1m"][asset]
                dq.clear()
       def _record_tick(self, symbol: str, ts: float, price: float):
        bucket = int(ts // 60) * 60
        with otc_lock:
            prev = otc_state["prices"].get(symbol, {}).get("price", price)
            direction = "up" if price > prev else ("down" if price < prev else "flat")
            otc_state["prices"][symbol] = {"price": price, "dir": direction, "t": time.time()}
            otc_state["ticks_count"] += 1
            candles = otc_state["candles_1m"][symbol]
            if not candles or candles[-1]["t"] != bucket:
                candles.append({"t": bucket, "o": price, "h": price, "l": price, "c": price})
            else:
                c = candles[-1]
                c["h"] = max(c["h"], price)
                c["l"] = min(c["l"], price)
                c["c"] = price

    def _process_tick(self, tick):
        if not isinstance(tick, list) or len(tick) < 3:
            return
        asset = tick[0]
        if not isinstance(asset, str) or asset not in SYMBOL_TO_NAME:
            return
        try:
            self._record_tick(asset, float(tick[1]), float(tick[2]))
        except (ValueError, TypeError):
            pass

    def _on_open(self, ws):
        with otc_lock:
            otc_state["connected"] = True
            otc_state["last_error"] = None

    def _on_error(self, ws, error):
        err = str(error)
        if "bytes-like" in err or "startswith" in err:
            return
        with otc_lock:
            otc_state["last_error"] = err

    def _on_close(self, ws, code, msg):
        with otc_lock:
            otc_state["connected"] = False
            otc_state["authenticated"] = False
            if code and code != 1000:
                otc_state["last_error"] = f"Closed (code={code}): {msg or 'Cloudflare/Network block'}"

    def _pull_35_and_stream(self, ws):
        now_ts = int(time.time())
        for sym in ASSET_SYMBOLS:
            try:
                hist_req = ["history/list/v2", {"asset": sym, "period": 60, "time": now_ts, "offset": 2100}]
                ws.send("42" + json.dumps(hist_req))
                time.sleep(0.04)
                ws.send("42" + json.dumps(["quotes/stream", [sym]]))
                time.sleep(0.03)
            except Exception:
                break

    def _on_message(self, ws, message):
        if not message:
            return
        if isinstance(message, bytes):
            text = message.decode("utf-8", errors="ignore")
            clean = self._strip_prefix(text)
            try:
                data = json.loads(clean)
                if isinstance(data, dict):
                    if "asset" in data and ("candles" in data or "history" in data):
                        self._load_history(data)
                    if "demoBalance" in data:
                        with otc_lock:
                            otc_state["balances"]["demo"] = data["demoBalance"]
                    if "liveBalance" in data:
                        with otc_lock:
                            otc_state["balances"]["live"] = data["liveBalance"]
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
            with otc_lock:
                ssid = otc_state["ssid"]
                is_demo = otc_state["is_demo"]
            if not ssid:
                with otc_lock:
                    otc_state["last_error"] = "بانتظار حقن مفتاح الجلسة (SSID) من اللوحة"
                return
            auth = ["authorization", {"session": ssid, "isDemo": is_demo, "tournamentId": 0}]
            ws.send("42" + json.dumps(auth, ensure_ascii=False))
            return
        if "notauthorized" in message:
            with otc_lock:
                otc_state["authenticated"] = False
                otc_state["last_error"] = "❌ مفتاح الجلسة (SSID) مرفوض أو منتهي الصلاحية"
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
                            otc_state["last_error"] = None
                        threading.Thread(target=self._pull_35_and_stream, args=(ws,), daemon=True).start()
                    elif event in ("s_history/list/v2", "history/list/v2") and isinstance(data, dict):
                        self._load_history(data)
                    elif event == "s_balance/list" and isinstance(data, dict):
                        with otc_lock:
                            if "demoBalance" in data:
                                otc_state["balances"]["demo"] = data["demoBalance"]
                            if "liveBalance" in data:
                                otc_state["balances"]["live"] = data["liveBalance"]
            except Exception:
                pass
      def start(self):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            self.reconnect_flag = False
            try:
                self.ws = websocket.WebSocketApp(
                    self.wss_url,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                    header=[
                        "Origin: https://quotex.io",
                        "User-Agent: Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
                    ],
                )
                def ping():
                    while self.running and not self.reconnect_flag:
                        time.sleep(25)
                        try:
                            if self.ws and self.ws.sock and self.ws.sock.connected:
                                self.ws.send("2")
                        except Exception:
                            pass
                threading.Thread(target=ping, daemon=True).start()
                self.ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
            except Exception as e:
                with otc_lock:
                    otc_state["last_error"] = str(e)
            if self.running and not self.reconnect_flag:
                time.sleep(4)

engine = QuotexLiveEngine()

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
    snapshot = {}
    with otc_lock:
        for sym, dq in otc_state["candles_1m"].items():
            if len(dq) >= 5:
                snapshot[SYMBOL_TO_NAME[sym]] = [[c["o"], c["h"], c["l"], c["c"]] for c in list(dq)[-35:]]
    if not snapshot:
        return {"ok": False, "error": "لا توجد شموع كافية بعد (تأكد من نجاح الاتصال وحقن SSID)"}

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
    signals_list = []
    raw_note = None
    try:
        parsed = json.loads(clean)
        signals_list = parsed.get("signals", [])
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
            ready = otc_state["authenticated"]
        if ready:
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

@app.get("/api/vip-state")
def api_vip_state():
    with otc_lock:
        assets_data = []
        for a in OTC_ASSETS:
            sym = a["symbol"]
            p_info = otc_state["prices"].get(sym, {})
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
            "connected": otc_state["connected"],
            "authenticated": otc_state["authenticated"],
            "last_error": otc_state["last_error"],
            "ticks": otc_state["ticks_count"],
            "balances": otc_state["balances"],
            "has_ssid": bool(otc_state["ssid"]),
            "is_demo": otc_state["is_demo"],
            "assets": assets_data,
            "ai": otc_state["latest_ai"],
        })

@app.post("/api/inject-ssid")
def api_inject_ssid():
    data = request.get_json(silent=True) or {}
    ssid = data.get("ssid", "")
    is_demo = int(data.get("is_demo", 1))
    if not isinstance(ssid, str) or len(ssid.strip()) < 10:
        return jsonify({"ok": False, "error": "يرجى إدخال مفتاح جلسة (SSID) صحيح"}), 400
    engine.inject_ssid(ssid, is_demo)
    return jsonify({"ok": True})

@app.post("/api/disconnect")
def api_disconnect():
    engine.disconnect()
    return jsonify({"ok": True})

@app.post("/api/analyze-now")
def api_analyze_now():
    try:
        return jsonify(run_ai_scan())
    except Exception as e:
        with otc_lock:
            otc_state["latest_ai"]["error"] = str(e)
        return jsonify({"ok": False, "error": str(e)}), 500
 VIP_HTML = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ASTRA MX16 · TITANIUM VIP AI</title>
<link href="https://googleapis.com" rel="stylesheet">
<style>
:root{--bg:#040814;--card:rgba(15,23,42,.75);--border:rgba(16,185,129,.25);--emerald:#10b981;--gold:#fbbf24;--red:#ef4444;--text:#f8fafc;--muted:#94a3b8}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Cairo',sans-serif;background:var(--bg);color:var(--text);padding:14px;min-height:100vh;background-image:radial-gradient(circle at 10% 10%,rgba(16,185,129,.12),transparent 40%),radial-gradient(circle at 90% 90%,rgba(251,191,36,.08),transparent 40%)}
.top{display:flex;justify-content:space-between;align-items:center;background:var(--card);border:1px solid var(--border);border-radius:18px;padding:14px 18px;margin-bottom:14px;backdrop-filter:blur(16px)}
.brand{font-size:18px;font-weight:900;background:linear-gradient(90deg,#34d399,#fbbf24);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.badges{display:flex;gap:8px;flex-wrap:wrap}
.badge{padding:5px 12px;border-radius:99px;font-size:11px;font-weight:800;border:1px solid}
.ok{background:rgba(16,185,129,.15);color:#34d399;border-color:rgba(16,185,129,.4)}
.err{background:rgba(239,68,68,.15);color:#f87171;border-color:rgba(239,68,68,.4)}
.box{background:var(--card);border:1px solid var(--border);border-radius:18px;padding:16px;margin-bottom:14px;backdrop-filter:blur(16px)}
.box-title{font-size:14px;font-weight:900;color:var(--gold);margin-bottom:10px;display:flex;justify-content:space-between;align-items:center}
.row{display:flex;gap:8px;flex-wrap:wrap}
input,select{flex:1;min-width:180px;background:rgba(2,6,23,.8);border:1px solid var(--border);color:#fff;padding:11px 14px;border-radius:12px;font-family:'JetBrains Mono',monospace;font-size:12px;outline:none}
input:focus{border-color:var(--emerald)}
button{padding:11px 18px;border:none;border-radius:12px;font-family:'Cairo',sans-serif;font-weight:900;font-size:13px;cursor:pointer;transition:.2s}
.btn-inject{background:linear-gradient(135deg,#10b981,#059669);color:#fff}
.btn-ai{background:linear-gradient(135deg,#f59e0b,#d97706);color:#000}
.btn-stop{background:rgba(239,68,68,.2);color:#f87171;border:1px solid rgba(239,68,68,.4)}
.alert{margin-top:10px;padding:10px 14px;border-radius:12px;background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.4);color:#fca5a5;font-size:12px;display:none}
.signals-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:10px}
.sig-card{background:rgba(2,6,23,.75);border:1px solid rgba(251,191,36,.35);border-radius:14px;padding:12px}
.sig-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
.call{color:#34d399;font-weight:900;background:rgba(16,185,129,.15);padding:3px 10px;border-radius:8px}
.put{color:#f87171;font-weight:900;background:rgba(239,68,68,.15);padding:3px 10px;border-radius:8px}
.pairs-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(155px,1fr));gap:8px}
.pair-card{background:rgba(2,6,23,.65);border:1px solid rgba(148,163,184,.15);border-radius:12px;padding:10px}
.pair-name{font-size:12px;font-weight:800;margin-bottom:4px}
.pair-price{font-family:'JetBrains Mono',monospace;font-size:13px;font-weight:700}
.up{color:#34d399}.down{color:#f87171}.flat{color:#94a3b8}
.candles-pill{font-size:10px;color:var(--gold);margin-top:4px;display:block}
</style>
</head>
<body>
<div class="top">
  <div>
    <div class="brand">⚡ ASTRA MX16 · TITANIUM VIP</div>
    <div style="font-size:11px;color:var(--muted)">16 OTC PAIRS · 35-CANDLE AI ENGINE</div>
  </div>
  <div class="badges">
    <span id="bWs" class="badge err">WS: غير متصل</span>
    <span id="bAuth" class="badge err">الحساب: غير مفعل</span>
    <span id="bTicks" class="badge ok">Ticks: 0</span>
  </div>
</div>

<div class="box">
  <div class="box-title">
    <span>🔑 حقن مفتاح الجلسة (Quotex SSID Injector)</span>
    <span id="balBox" style="font-size:12px;color:#34d399"></span>
  </div>
  <div class="row">
    <input id="ssidInput" type="text" placeholder="الصق مفتاح SSID هنا واضغط اتصال...">
    <select id="accType" style="max-width:130px;font-family:'Cairo'">
      <option value="1">حساب تجريبي (Demo)</option>
      <option value="0">حساب حقيقي (Live)</option>
    </select>
    <button class="btn-inject" onclick="injectSSID()">🚀 حقن واتصال</button>
    <button class="btn-stop" onclick="stopEngine()">إيقاف</button>
  </div>
  <div id="errBox" class="alert"></div>
</div>

<div class="box">
  <div class="box-title">
    <span>🧠 توصيات الذكاء الاصطناعي الحية (1m & 5m)</span>
    <button class="btn-ai" onclick="analyzeNow()">⚡ تحليل فوري الآن</button>
  </div>
  <div id="aiMeta" style="font-size:11px;color:var(--muted);margin-bottom:10px">بانتظار سحب 35 شمعة وتشغيل التحليل...</div>
  <div id="signalsGrid" class="signals-grid"></div>
</div>

<div class="box">
  <div class="box-title"><span>📊 مراقب الأزواج الـ 16 والشموع المسحوبة (هدف 35 شمعة)</span></div>
  <div id="pairsGrid" class="pairs-grid"></div>
</div>

<script>
async function injectSSID(){
  const ssid = document.getElementById('ssidInput').value.trim();
  const is_demo = document.getElementById('accType').value;
  if(!ssid){ alert('يرجى لصق مفتاح SSID أولاً'); return; }
  const r = await fetch('/api/inject-ssid',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ssid,is_demo})});
  const d = await r.json();
  if(!d.ok) alert(d.error);
  else { document.getElementById('ssidInput').value=''; refresh(); }
}
async function stopEngine(){
  await fetch('/api/disconnect',{method:'POST'});
  refresh();
}
async function analyzeNow(){
  document.getElementById('aiMeta').innerText = '⏳ جاري تحليل الـ 35 شمعة بالذكاء الاصطناعي...';
  const r = await fetch('/api/analyze-now',{method:'POST'});
  const d = await r.json();
  if(!d.ok) document.getElementById('aiMeta').innerText = '❌ خطأ: ' + d.error;
  refresh();
}
async function refresh(){
  try{
    const r = await fetch('/api/vip-state');
    const s = await r.json();
    const bWs = document.getElementById('bWs');
    bWs.className = 'badge ' + (s.connected ? 'ok' : 'err');
    bWs.innerText = s.connected ? 'WS: متصل ✅' : 'WS: غير متصل';

    const bAuth = document.getElementById('bAuth');
    bAuth.className = 'badge ' + (s.authenticated ? 'ok' : 'err');
    bAuth.innerText = s.authenticated ? 'الجلسة: نشطة 🟢' : 'الجلسة: بانتظار SSID';

    document.getElementById('bTicks').innerText = 'Ticks: ' + s.ticks;
    if(s.balances.demo !== null || s.balances.live !== null){
      document.getElementById('balBox').innerText = `Demo: $${s.balances.demo ?? '-'} | Live: $${s.balances.live ?? '-'}`;
    }
    const errBox = document.getElementById('errBox');
    if(s.last_error){ errBox.style.display='block'; errBox.innerText = 'تنبيه السيرفر: ' + s.last_error; }
    else { errBox.style.display='none'; }

    if(s.ai && s.ai.updated_at){
      document.getElementById('aiMeta').innerText = `آخر تحديث: ${s.ai.updated_at} | الأزواج المحللة: ${s.ai.pairs_analyzed}` + (s.ai.error ? ` | خطأ: ${s.ai.error}` : '');
      const sg = document.getElementById('signalsGrid');
      if(s.ai.signals && s.ai.signals.length){
        sg.innerHTML = s.ai.signals.map(x => `
          <div class="sig-card">
            <div class="sig-head">
              <strong>${x.pair} (${x.timeframe})</strong>
              <span class="${(x.action||'').toLowerCase()==='call'?'call':'put'}">${x.action} · ${x.confidence}%</span>
            </div>
            <div style="font-size:11px;color:#cbd5e1">${x.reason || ''}</div>
          </div>`).join('');
      } else {
        sg.innerHTML = `<div style="font-size:12px;color:var(--muted)">${s.ai.raw_note || 'لا توجد صفقات تتجاوز 85% حالياً'}</div>`;
      }
    }

    document.getElementById('pairsGrid').innerHTML = s.assets.map(a => `
      <div class="pair-card">
        <div class="pair-name">${a.flag} ${a.name}</div>
        <div class="pair-price ${a.dir}">${a.price !== null ? a.price : '---'}</div>
        <span class="candles-pill">الشموع المسحوبة: ${a.candles} / 35</span>
      </div>`).join('');
  }catch(e){}
}
setInterval(refresh, 2500);
refresh();
</script>
</body>
</html>
"""

def startup():
    feed.start()
    with otc_lock:
        has_ssid = bool(otc_state["ssid"])
    if has_ssid:
        engine.start()
    threading.Thread(target=_auto_ai_loop, daemon=True).start()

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
          dq.extend(parsed)

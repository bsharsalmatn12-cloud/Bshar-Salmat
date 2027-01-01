"""ASTRA MX16 VIP · Direct Browser Quotex Engine + 35-Candle OTC + Experiential AI."""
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

VERSION = "MX16-DIRECT-VIP-5.0"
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
        return {"ok": False, "error": "بانتظار وصول 5 شموع على الأقل من المتصفح"}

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
:root{--bg:#040814;--card:rgba(15,23,42,.82);--border:rgba(16,185,129,.28);--emerald:#10b981;--gold:#fbbf24;--red:#ef4444;--text:#f8fafc;--muted:#94a3b8}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Cairo',sans-serif;background:var(--bg);color:var(--text);padding:14px;min-height:100vh;background-image:radial-gradient(circle at 10% 10%,rgba(16,185,129,.12),transparent 40%),radial-gradient(circle at 90% 90%,rgba(251,191,36,.08),transparent 40%)}
.top{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;background:var(--card);border:1px solid var(--border);border-radius:18px;padding:14px 18px;margin-bottom:14px;backdrop-filter:blur(16px)}
.brand{font-size:18px;font-weight:900;background:linear-gradient(90deg,#34d399,#fbbf24);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.badges{display:flex;gap:8px;flex-wrap:wrap}
.badge{padding:5px 12px;border-radius:99px;font-size:11px;font-weight:800;border:1px solid}
.ok{background:rgba(16,185,129,.15);color:#34d399;border-color:rgba(16,185,129,.4)}
.err{background:rgba(239,68,68,.15);color:#f87171;border-color:rgba(239,68,68,.4)}
.box{background:var(--card);border:1px solid var(--border);border-radius:18px;padding:16px;margin-bottom:14px;backdrop-filter:blur(16px)}
.box-title{font-size:14px;font-weight:900;color:var(--gold);margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
.row{display:flex;gap:8px;flex-wrap:wrap}
input,select{flex:1;min-width:170px;background:rgba(2,6,23,.85);border:1px solid var(--border);color:#fff;padding:11px 14px;border-radius:12px;font-family:'JetBrains Mono',monospace;font-size:12px;outline:none}
button{padding:11px 18px;border:none;border-radius:12px;font-family:'Cairo',sans-serif;font-weight:900;font-size:13px;cursor:pointer}
.btn-inject{background:linear-gradient(135deg,#10b981,#059669);color:#fff}
.btn-ai{background:linear-gradient(135deg,#f59e0b,#d97706);color:#000}
.btn-stop{background:rgba(239,68,68,.2);color:#f87171;border:1px solid rgba(239,68,68,.4)}
.alert{margin-top:10px;padding:10px 14px;border-radius:12px;background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.4);color:#fca5a5;font-size:12px;display:none}
.signals-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:10px}
.sig-card{background:rgba(2,6,23,.8);border:1px solid rgba(251,191,36,.35);border-radius:14px;padding:12px}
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
    <div style="font-size:11px;color:var(--muted)">DIRECT BROWSER ENGINE · 16 OTC · 35 CANDLES</div>
  </div>
  <div class="badges">
    <span id="bWs" class="badge err">WS: غير متصل</span>
    <span id="bAuth" class="badge err">الحساب: بانتظار SSID</span>
    <span id="bTicks" class="badge ok">Ticks: 0</span>
  </div>
</div>

<div class="box">
  <div class="box-title">
    <span>🔑 حقن مفتاح الجلسة المباشر (Quotex SSID)</span>
    <span id="balBox" style="font-size:12px;color:#34d399"></span>
  </div>
  <div class="row">
    <input id="ssidInput" type="text" placeholder="الصق مفتاح SSID هنا واضغط حقن واتصال...">
    <select id="accType" style="max-width:135px;font-family:'Cairo'">
      <option value="1">تجريبي (Demo)</option>
      <option value="0">حقيقي (Live)</option>
    </select>
    <button class="btn-inject" onclick="startBrowserConnect()">🚀 حقن واتصال</button>
    <button class="btn-stop" onclick="stopBrowserConnect()">إيقاف</button>
  </div>
  <div id="errBox" class="alert"></div>
</div>

<div class="box">
  <div class="box-title">
    <span>🧠 توصيات الذكاء الاصطناعي الحية (1m & 5m)</span>
    <button class="btn-ai" onclick="analyzeNow()">⚡ تحليل فوري الآن</button>
  </div>
  <div id="aiMeta" style="font-size:11px;color:var(--muted);margin-bottom:10px">بانتظار حقن SSID وسحب 35 شمعة...</div>
  <div id="signalsGrid" class="signals-grid"></div>
</div>

<div class="box">
  <div class="box-title"><span>📊 مراقب الأزواج الـ 16 والشموع المسحوبة (هدف 35 شمعة)</span></div>
  <div id="pairsGrid" class="pairs-grid"></div>
</div>
<script>
const ASSETS = [
  {symbol:"USDEGP_otc",name:"USD/EGP",flag:"🇪🇬"},{symbol:"USDARS_otc",name:"USD/ARS",flag:"🇦🇷"},
  {symbol:"USDBDT_otc",name:"USD/BDT",flag:"🇧🇩"},{symbol:"USDNGN_otc",name:"USD/NGN",flag:"🇳🇬"},
  {symbol:"USDJPY_otc",name:"USD/JPY",flag:"🇯🇵"},{symbol:"USDMXN_otc",name:"USD/MXN",flag:"🇲🇽"},
  {symbol:"EURJPY_otc",name:"EUR/JPY",flag:"🇪🇺"},{symbol:"USDIDR_otc",name:"USD/IDR",flag:"🇮🇩"},
  {symbol:"USDCOP_otc",name:"USD/COP",flag:"🇨🇴"},{symbol:"USDDZD_otc",name:"USD/DZD",flag:"🇩🇿"},
  {symbol:"XAGUSD_otc",name:"Silver",flag:"🥈"}, {symbol:"USDINR_otc",name:"USD/INR",flag:"🇮🇳"},
  {symbol:"USDPHP_otc",name:"USD/PHP",flag:"🇵🇭"},{symbol:"EURUSD_otc",name:"EUR/USD",flag:"🇪🇺"},
  {symbol:"USDPKR_otc",name:"USD/PKR",flag:"🇵🇰"},{symbol:"USDZAR_otc",name:"USD/ZAR",flag:"🇿🇦"}
];

let qWs = null, pingTimer = null;
let wsConnected = false, authOk = false, ticksDelta = 0, totalTicks = 0;
let livePrices = {}, candleStore = {}, demoBal = null, liveBal = null;
ASSETS.forEach(a => candleStore[a.symbol] = []);

function showErr(msg){
  const el = document.getElementById('errBox');
  if(!msg){ el.style.display='none'; return; }
  el.style.display='block'; el.innerText = msg;
}

function cleanSSID(raw){
  let s = raw.trim();
  if(s.includes('"session"')){
    try{ s = s.split('"session"')[1].split(':')[1].trim().replace(/^["'{[\s]+/, '').split('"')[0]; }catch(e){}
  }
  return s;
}

function recordTick(sym, ts, pr){
  if(!candleStore[sym]) return;
  const prev = livePrices[sym] ? livePrices[sym].price : pr;
  const dir = pr > prev ? 'up' : (pr < prev ? 'down' : 'flat');
  livePrices[sym] = {price: pr, dir};
  ticksDelta++; totalTicks++;
  const b = Math.floor(ts / 60) * 60;
  const arr = candleStore[sym];
  if(!arr.length || arr[arr.length-1].t !== b){
    arr.push({t:b, o:pr, h:pr, l:pr, c:pr});
    if(arr.length > 35) arr.shift();
  } else {
    const c = arr[arr.length-1];
    if(pr > c.h) c.h = pr;
    if(pr < c.l) c.l = pr;
    c.c = pr;
  }
}

function loadHistoryObj(d){
  if(!d || !d.asset || !candleStore[d.asset]) return;
  const raw = d.candles || d.history || [];
  if(!Array.isArray(raw) || !raw.length) return;
  const parsed = [];
  if(Array.isArray(raw[0]) && raw[0].length >= 5){
    raw.slice(-35).forEach(c => parsed.push({t:Number(c[0]), o:Number(c[1]), c:Number(c[2]), h:Number(c[3]), l:Number(c[4])}));
  } else if(Array.isArray(raw[0]) && raw[0].length >= 2){
    const map = {};
    raw.forEach(e => {
      const b = Math.floor(Number(e[0])/60)*60, p = Number(e[1]);
      if(!map[b]) map[b] = {t:b, o:p, h:p, l:p, c:p};
      else { map[b].h = Math.max(map[b].h, p); map[b].l = Math.min(map[b].l, p); map[b].c = p; }
    });
    Object.keys(map).sort().slice(-35).forEach(k => parsed.push(map[k]));
  }
  if(parsed.length) candleStore[d.asset] = parsed;
}

function startBrowserConnect(){
  const raw = document.getElementById('ssidInput').value;
  const ssid = cleanSSID(raw);
  const isDemo = Number(document.getElementById('accType').value);
  if(ssid.length < 10){ showErr('يرجى لصق مفتاح SSID صحيح'); return; }
  localStorage.setItem('mx16_ssid', ssid);
  showErr(null);
  stopBrowserConnect(false);

  const host = ['ws2','quotex','com'].join('.');
  qWs = new WebSocket(`wss://${host}/socket.io/?EIO=4&transport=websocket`);
  qWs.binaryType = 'arraybuffer';

  qWs.onopen = () => {
    wsConnected = true;
    pingTimer = setInterval(() => { if(qWs && qWs.readyState===1) qWs.send('2'); }, 25000);
  };

  qWs.onmessage = (ev) => {
    if(ev.data instanceof ArrayBuffer){
      const txt = new TextDecoder().decode(ev.data);
      const idx = Math.min(...[txt.indexOf('['), txt.indexOf('{')].filter(i => i >= 0));
      if(idx >= 0){
        try{
          const d = JSON.parse(txt.slice(idx));
          if(d && d.asset) loadHistoryObj(d);
          if(d && d.demoBalance !== undefined) demoBal = d.demoBalance;
          if(d && d.liveBalance !== undefined) liveBal = d.liveBalance;
          if(Array.isArray(d)){
            const items = Array.isArray(d[0]) ? d : [d];
            items.forEach(it => { if(Array.isArray(it) && it.length>=3) recordTick(it[0], Number(it[1]), Number(it[2])); });
          }
        }catch(e){}
      }
      return;
    }
    const msg = String(ev.data);
    if(msg === '2'){ qWs.send('3'); return; }
    if(msg.startsWith('40')){
      qWs.send('42' + JSON.stringify(['authorization', {session: ssid, isDemo, tournamentId: 0}]));
      return;
    }
    if(msg.includes('notauthorized')){
      authOk = false; showErr('❌ مفتاح الجلسة (SSID) غير صالح أو منتهي الصلاحية'); return;
    }
    if(msg.startsWith('42')){
      try{
        const p = JSON.parse(msg.slice(2));
        if(p[0]==='successauth' || p[0]==='s_authorization'){
          authOk = true; showErr(null);
          const nowTs = Math.floor(Date.now()/1000);
          ASSETS.forEach((a, i) => setTimeout(() => {
            if(qWs && qWs.readyState===1){
              qWs.send('42' + JSON.stringify(['history/list/v2', {asset:a.symbol, period:60, time:nowTs, offset:2100}]));
              qWs.send('42' + JSON.stringify(['quotes/stream', [a.symbol]]));
            }
          }, i * 60));
        } else if((p[0]==='s_history/list/v2' || p[0]==='history/list/v2') && p[1]){
          loadHistoryObj(p[1]);
        }
      }catch(e){}
    }
  };

  qWs.onerror = () => showErr('⚠️ تعذر الاتصال بسوكيت Quotex من المتصفح (أوقف VPN أو جرب شبكة أخرى)');
  qWs.onclose = () => { wsConnected = false; authOk = false; };
}

function stopBrowserConnect(clearSaved=true){
  if(clearSaved) localStorage.removeItem('mx16_ssid');
  if(pingTimer) clearInterval(pingTimer);
  if(qWs){ try{ qWs.close(); }catch(e){} qWs = null; }
  wsConnected = false; authOk = false;
}

async function syncWithRender(){
  const pricesOnly = {};
  Object.keys(livePrices).forEach(k => pricesOnly[k] = livePrices[k].price);
  if(authOk){
    try{
      await fetch('/api/bridge-push', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({
          connected: wsConnected, authenticated: authOk,
          ticks_delta: ticksDelta, prices: pricesOnly, candles: candleStore
        })
      });
      ticksDelta = 0;
    }catch(e){}
  }
  renderUI();
}

async function analyzeNow(){
  document.getElementById('aiMeta').innerText = '⏳ جاري إرسال الـ 35 شمعة للذكاء الاصطناعي...';
  await syncWithRender();
  const r = await fetch('/api/analyze-now', {method:'POST'});
  const d = await r.json();
  if(!d.ok){ document.getElementById('aiMeta').innerText = '❌ ' + d.error; return; }
  const ai = d.data;
  document.getElementById('aiMeta').innerText = `آخر تحديث: ${ai.updated_at} | الأزواج المحللة: ${ai.pairs_analyzed}` + (ai.error ? ` | خطأ: ${ai.error}` : '');
  const sg = document.getElementById('signalsGrid');
  if(ai.signals && ai.signals.length){
    sg.innerHTML = ai.signals.map(x => `
      <div class="sig-card">
        <div class="sig-head"><strong>${x.pair} (${x.timeframe})</strong>
        <span class="${(x.action||'').toLowerCase()==='call'?'call':'put'}">${x.action} · ${x.confidence}%</span></div>
        <div style="font-size:11px;color:#cbd5e1">${x.reason || ''}</div>
      </div>`).join('');
  } else {
    sg.innerHTML = `<div style="font-size:12px;color:var(--muted)">${ai.raw_note || 'لا توجد صفقات تتجاوز 85% حالياً'}</div>`;
  }
}

function renderUI(){
  const bWs = document.getElementById('bWs');
  bWs.className = 'badge ' + (wsConnected ? 'ok' : 'err');
  bWs.innerText = wsConnected ? 'WS: متصل ✅' : 'WS: غير متصل';
  const bAuth = document.getElementById('bAuth');
  bAuth.className = 'badge ' + (authOk ? 'ok' : 'err');
  bAuth.innerText = authOk ? 'الحساب: نشط 🟢' : 'الحساب: بانتظار SSID';
  document.getElementById('bTicks').innerText = 'Ticks: ' + totalTicks;
  if(demoBal !== null || liveBal !== null){
    document.getElementById('balBox').innerText = `Demo: $${demoBal ?? '-'} | Live: $${liveBal ?? '-'}`;
  }
  document.getElementById('pairsGrid').innerHTML = ASSETS.map(a => {
    const p = livePrices[a.symbol];
    const cLen = candleStore[a.symbol] ? candleStore[a.symbol].length : 0;
    return `<div class="pair-card">
      <div class="pair-name">${a.flag} ${a.name} (OTC)</div>
      <div class="pair-price ${p ? p.dir : 'flat'}">${p ? p.price : '---'}</div>
      <span class="candles-pill">الشموع المسحوبة: ${cLen} / 35</span>
    </div>`;
  }).join('');
}

setInterval(syncWithRender, 3000);
renderUI();
window.addEventListener('load', () => {
  const saved = localStorage.getItem('mx16_ssid');
  if(saved){ document.getElementById('ssidInput').value = saved; }
});
</script>
</body>
</html>
"""

def startup():
    feed.start()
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

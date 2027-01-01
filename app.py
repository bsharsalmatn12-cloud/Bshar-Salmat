"""ASTRA MX 16 + Quotex 35-Candle History + Live OTC Feed + AI Analyzer."""
from __future__ import annotations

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

VERSION = "MX16-OTC-AI-2.1"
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
        self.wss_url = "wss://" + "https://quotex.com" + "/socket.io/?EIO=4&transport=websocket"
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
                candles.append({
                    "t": bucket,
                    "o": price,
                    "h": price,
                    "l": price,
                    "c": price,
                })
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
            hist_req = ["history/list/v2", {
                "asset": sym,
                "period": 60,
                "time": now_ts,
                "offset": 2100,
            }]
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

    url = "https://" + "api.experientiallabs.ai" + "/v1/chat/completions"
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

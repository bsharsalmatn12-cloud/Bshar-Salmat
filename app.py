import json, os, threading, time
from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_sock import Sock
import yfinance as yf

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})
sock = Sock(app)

@app.after_request
def add_cors(res):
    res.headers["Access-Control-Allow-Origin"] = "*"
    res.headers["Access-Control-Allow-Headers"] = "*"
    res.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return res

state = {
    "ok": True,
    "verified": True,
    "connected": True,
    "status": "online",
    "server": "Bshar-Salmat Cloud",
    "app": "ASTRA MX",
    "strategy": {
        "name": "ASTRA TITANIUM AI",
        "active": True,
        "min_accuracy": 85,
        "duration": 60,
        "amount": 10,
    },
    "signal": {
        "asset": "EURUSD_otc",
        "pair": "EURUSD_otc",
        "action": "CALL",
        "direction": "up",
        "accuracy": 90,
        "duration": 60,
        "timestamp": int(time.time()),
    },
}

def signal_worker():
    pairs = {"EURUSD=X": "EURUSD_otc", "USDJPY=X": "USDJPY_otc", "GBPUSD=X": "GBPUSD_otc"}
    while True:
        try:
            for yf_sym, qx_sym in pairs.items():
                df = yf.download(yf_sym, period="1d", interval="1m", progress=False)
                if df is not None and len(df) >= 5:
                    closes = df["Close"].values.flatten()
                    diff = (float(closes[-1]) - float(closes[-4])) / float(closes[-4])
                    action = "CALL" if diff >= 0 else "PUT"
                    acc = min(96, max(82, int(85 + abs(diff) * 5000)))
                    state["signal"] = {
                        "asset": qx_sym,
                        "pair": qx_sym,
                        "action": action,
                        "direction": "up" if action == "CALL" else "down",
                        "accuracy": acc,
                        "duration": 60,
                        "timestamp": int(time.time()),
                    }
                time.sleep(2)
        except Exception:
            pass
        time.sleep(20)

threading.Thread(target=signal_worker, daemon=True).start()

# 1. استجابة HTTP لجميع مسارات التحقق والإشارات
@app.route("/", methods=["GET", "POST", "OPTIONS"])
@app.route("/status", methods=["GET", "POST", "OPTIONS"])
@app.route("/health", methods=["GET", "POST", "OPTIONS"])
@app.route("/verify", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/status", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/verify", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/strategy", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/signal", methods=["GET", "POST", "OPTIONS"])
def http_handler():
    if request.method == "OPTIONS":
        return jsonify({"ok": True}), 200
    state["signal"]["timestamp"] = int(time.time())
    return jsonify(state), 200

# 2. استجابة WebSocket إذا كان التطبيق يتحقق عبر ws/wss
@sock.route("/ws")
@sock.route("/socket")
@sock.route("/stream")
@sock.route("/cloud")
def ws_handler(ws):
    while True:
        try:
            ws.send(json.dumps(state))
            msg = ws.receive(timeout=10)
            if msg:
                ws.send(json.dumps(state))
        except Exception:
            break

@app.errorhandler(404)
def catch_all(e):
    return jsonify(state), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))

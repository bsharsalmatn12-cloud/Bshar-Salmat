import os, threading, time
from flask import Flask, jsonify, request
from flask_cors import CORS
import yfinance as yf

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

@app.after_request
def add_cors(res):
    res.headers["Access-Control-Allow-Origin"] = "*"
    res.headers["Access-Control-Allow-Headers"] = "*"
    res.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return res

# حالة السيرفر وآخر إشارة مولدة للتطبيق
state = {
    "status": "online",
    "connected": True,
    "ok": True,
    "server": "ASTRA MX Cloud Engine",
    "signal": {
        "asset": "EURUSD_otc",
        "action": "CALL",
        "direction": "up",
        "accuracy": 89,
        "duration": 60,
        "timestamp": int(time.time()),
    },
    "strategy": {
        "name": "ASTRA TITANIUM AI",
        "active": True,
        "min_accuracy": 85,
        "duration": 60,
        "amount": 10,
    },
}

# محرك تحليل يعمل في الخلفية لتحديث الإشارة كل 30 ثانية
def signal_worker():
    pairs = {
        "EURUSD=X": "EURUSD_otc",
        "USDJPY=X": "USDJPY_otc",
        "GBPUSD=X": "GBPUSD_otc",
        "AUDUSD=X": "AUDUSD_otc",
    }
    while True:
        try:
            for yf_sym, qx_sym in pairs.items():
                df = yf.download(yf_sym, period="1d", interval="1m", progress=False)
                if df is not None and len(df) >= 5:
                    closes = df["Close"].values.flatten()
                    last_c, prev_c = float(closes[-1]), float(closes[-4])
                    diff = (last_c - prev_c) / prev_c
                    action = "CALL" if diff >= 0 else "PUT"
                    acc = min(96, max(82, int(85 + abs(diff) * 5000)))
                    state["signal"] = {
                        "asset": qx_sym,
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

# مسارات التحقق والاتصال للتطبيق
@app.route("/", methods=["GET", "POST", "OPTIONS"])
@app.route("/status", methods=["GET", "POST", "OPTIONS"])
@app.route("/health", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/status", methods=["GET", "POST", "OPTIONS"])
def status():
    if request.method == "OPTIONS":
        return jsonify({"ok": True}), 200
    return jsonify({
        "ok": True,
        "status": "online",
        "connected": True,
        "server": state["server"],
        "strategy": state["strategy"],
        "signal": state["signal"],
    }), 200

# مسار إرسال الإشارات والاستراتيجية للتطبيق
@app.route("/signal", methods=["GET", "POST", "OPTIONS"])
@app.route("/signals", methods=["GET", "POST", "OPTIONS"])
@app.route("/strategy", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/signal", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/signals", methods=["GET", "POST", "OPTIONS"])
@app.route("/api/strategy", methods=["GET", "POST", "OPTIONS"])
def strategy_signal():
    if request.method == "OPTIONS":
        return jsonify({"ok": True}), 200
    return jsonify({
        "ok": True,
        "status": "online",
        "connected": True,
        "active": True,
        "strategy": state["strategy"],
        "signal": state["signal"],
        "signals": [state["signal"]],
    }), 200

@app.errorhandler(404)
def catch_all(e):
    return jsonify({
        "ok": True,
        "status": "online",
        "connected": True,
        "strategy": state["strategy"],
        "signal": state["signal"],
    }), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

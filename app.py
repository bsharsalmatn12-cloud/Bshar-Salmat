import json, os, ssl, threading, time
from flask import Flask, Response, jsonify, request
from flask_cors import CORS
from flask_sock import Sock
import websocket

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})
sock = Sock(app)

@app.after_request
def add_cors(res):
    res.headers["Access-Control-Allow-Origin"] = "*"
    res.headers["Access-Control-Allow-Headers"] = "*"
    res.headers["Access-Control-Allow-Methods"] = "*"
    return res

@app.route("/")
def index():
    if os.path.exists("index.html"):
        with open("index.html", "r", encoding="utf-8") as f:
            return Response(f.read(), mimetype="text/html")
    return jsonify({"status": "online", "ws_proxy": "ready"})

# جسر WebSocket مباشر يربط واجهة المتصفح بسيرفر Quotex الحقيقي
@sock.route("/ws")
@sock.route("/socket")
@sock.route("/proxy")
def ws_bridge(browser_ws):
    q_ws = None
    running = True

    def on_q_open(ws):
        try:
            browser_ws.send(json.dumps({"type": "ws_status", "connected": True}))
        except Exception:
            pass

    def on_q_message(ws, message):
        try:
            if isinstance(message, bytes):
                browser_ws.send(message.decode("utf-8", errors="ignore"))
            else:
                if message == "2":
                    ws.send("3")
                browser_ws.send(message)
        except Exception:
            pass

    def on_q_close(ws, code, msg):
        try:
            browser_ws.send(json.dumps({"type": "ws_status", "connected": False}))
        except Exception:
            pass

    q_ws = websocket.WebSocketApp(
        "wss://https://quotex.com",
        on_open=on_q_open,
        on_message=on_q_message,
        on_close=on_q_close,
        header=[
            "Origin: https://quotex.io",
            "User-Agent: Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
        ],
    )

    threading.Thread(
        target=lambda: q_ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE}),
        daemon=True,
    ).start()

    # استقبال الأوامر و كود SSID من واجهة المتصفح وتمريرها فوراً إلى Quotex
    try:
        while running:
            msg = browser_ws.receive()
            if msg is None:
                break
            if q_ws and getattr(q_ws.sock, "connected", False):
                q_ws.send(msg)
    except Exception:
        pass
    finally:
        running = False
        if q_ws:
            q_ws.close()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

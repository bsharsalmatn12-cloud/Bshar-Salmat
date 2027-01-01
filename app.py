import os, json
from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_sock import Sock

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})
sock = Sock(app)

@app.after_request
def open_tunnel_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    return response

# 1. بوابة HTTP لأي تطبيق خارجي
@app.route("/api/tunnel", methods=["GET", "POST", "OPTIONS"])
def http_tunnel():
    if request.method == "OPTIONS":
        return jsonify({"ok": True}), 200
    payload = request.get_json(silent=True) or {}
    return jsonify({"status": "connected", "tunnel": "open", "echo": payload}), 200

# 2. نفق WebSocket الحي (wss://https://your-domain.com)
@sock.route("/ws")
def ws_tunnel(ws):
    while True:
        data = ws.receive()
        if data is None:
            break
        ws.send(json.dumps({"status": "connected", "received": data}))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))

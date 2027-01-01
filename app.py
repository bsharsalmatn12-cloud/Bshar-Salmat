import os, time
from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

@app.before_request
def log_app_request():
    # طباعة الرابط والبيانات التي يرسلها تطبيق ASTRA MX في سجلات Render
    print(f"[ASTRA REQUEST] {request.method} {request.path} | Args: {dict(request.args)} | Body: {request.get_data(as_text=True)}")

@app.after_request
def add_cors(res):
    res.headers["Access-Control-Allow-Origin"] = "*"
    res.headers["Access-Control-Allow-Headers"] = "*"
    res.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return res

@app.route("/", defaults={"path": ""}, methods=["GET", "POST", "OPTIONS"])
@app.route("/<path:path>", methods=["GET", "POST", "OPTIONS"])
def universal_astra_endpoint(path):
    if request.method == "OPTIONS":
        return jsonify({"ok": True}), 200

    return jsonify({
        "ok": True,
        "success": True,
        "status": "online",
        "state": "connected",
        "connected": True,
        "verified": True,
        "valid": True,
        "app": "ASTRA MX",
        "version": "1.0",
        "server": "Bshar-Salmat",
        "strategy": "ASTRA_AI",
        "active": True,
        "signal": "WAIT",
        "timestamp": int(time.time())
    }), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))

# ============================================================
#  AI INTEGRATION (Experiential Labs)
# ============================================================
def _get_ai_client():
    key = os.environ.get("XPL_API_KEY", "").strip()
    if not key:
        return None
    return OpenAI(
        base_url="https://experientiallabs.ai",
        api_key=key,
    )

@app.get("/test-ai")
def test_ai():
    client = _get_ai_client()
    if not client:
        return jsonify({"ok": False, "error": "XPL_API_KEY غير موجود في إعدادات السيرفر"}), 500
    try:
        res = client.chat.completions.create(
            model="deepseek-flash-latest",
            messages=[{"role": "user", "content": "قل: الاتصال ناجح!"}],
        )
        return jsonify({
            "ok": True,
            "model": "deepseek-flash-latest",
            "reply": res.choices[0].message.content,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/ai", methods=["POST", "OPTIONS"])
def ask_ai():
    if request.method == "OPTIONS":
        return "", 204
    client = _get_ai_client()
    if not client:
        return failure("XPL_API_KEY missing on server", 503)
    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return failure("prompt required", 400)
    try:
        res = client.chat.completions.create(
            model=data.get("model", "deepseek-flash-latest"),
            messages=[{"role": "user", "content": prompt.strip()}],
        )
        return jsonify({
            "ok": True,
            "reply": res.choices[0].message.content,
        })
    except Exception as e:
        return failure(str(e), 500)

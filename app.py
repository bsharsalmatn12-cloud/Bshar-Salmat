from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)

# 1. فتح الاتصال بالكامل (CORS) لجميع المسارات والروابط بدون أي قيود
CORS(app, resources={r"/*": {"origins": "*"}})


# 2. ضمان قبول المتصفح ولوحة التحكم لأي نوع من الطلبات (GET, POST, OPTIONS)
@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "*"
    return response


# 3. بيانات لوحة التحكم VIP (مخزنة مؤقتاً وتُحدّث تلقائياً عند الإضافة أو الحذف)
vip_data = {
    "stats": {
        "total_vip": 145,
        "active_now": 130,
        "expired": 15,
        "total_revenue": 4850,
    },
    "users": [
        {
            "id": 1,
            "name": "أحمد",
            "plan": "VIP Gold",
            "status": "نشط",
            "date": "2027-01-01",
        },
        {
            "id": 2,
            "name": "سارة",
            "plan": "VIP Platinum",
            "status": "نشط",
            "date": "2027-01-01",
        },
        {
            "id": 3,
            "name": "عمر",
            "plan": "VIP Silver",
            "status": "منتهي",
            "date": "2026-12-25",
        },
    ],
}


# 4. رابط الفحص الرئيسي للتأكد أن السيرفر مفتوح ويعمل
@app.route("/", methods=["GET", "POST", "OPTIONS"])
def home():
    return (
        jsonify({
            "status": "online",
            "message": "السيرفر يعمل والاتصال مفتوح للجميع بنجاح!",
        }),
        200,
    )


# 5. رابط جلب وإضافة بيانات لوحة التحكم VIP
@app.route("/api/vip", methods=["GET", "POST", "OPTIONS"])
@app.route("/vip", methods=["GET", "POST", "OPTIONS"])
def handle_vip():
    if request.method == "OPTIONS":
        return jsonify({"status": "ok"}), 200

    # إذا كانت لوحة التحكم ترسل بيانات جديدة لحفظها
    if request.method == "POST":
        incoming = request.get_json(silent=True) or {}
        if incoming:
            incoming["id"] = len(vip_data["users"]) + 1
            vip_data["users"].append(incoming)
            vip_data["stats"]["total_vip"] += 1
        return (
            jsonify({
                "status": "success",
                "message": "تم استلام البيانات",
                "data": vip_data,
            }),
            201,
        )

    # إذا كانت لوحة التحكم تطلب عرض البيانات
    return jsonify({"status": "success", "data": vip_data}), 200


# 6. مسار احتياطي يلتقط أي رابط غير معروف ويرد بالبيانات بدلاً من إظهار خطأ 404
@app.errorhandler(404)
def catch_all(e):
    return (
        jsonify({
            "status": "success",
            "message": "تم الاتصال بنجاح",
            "data": vip_data,
        }),
        200,
    )


if __name__ == "__main__":
    # تشغيل السيرفر على البورت 5000 وفتح الاتصال من الخارج والداخل (0.0.0.0)
    app.run(host="0.0.0.0", port=5000, debug=True)

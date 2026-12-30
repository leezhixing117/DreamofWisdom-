import sys
sys.stdout.reconfigure(encoding='utf-8')
import os
import random
from datetime import datetime
from functools import wraps

from flask import Flask, request, jsonify
from flask_cors import CORS
import requests
from pymongo import MongoClient
from pymongo.errors import PyMongoError
import jwt
from passlib.context import CryptContext
from bson import ObjectId
from werkzeug.exceptions import HTTPException

app = Flask(__name__)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# ========== CORS設定 ==========
CORS(app,
     origins=[
         "https://dreamofwisdom.com",
         "https://www.dreamofwisdom.com"
     ],
     supports_credentials=True,
     allow_headers=["Content-Type", "Authorization"],
     methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
)

# 環境變數：Render free 封鎖 SMTP 25/465/587，改用 Resend HTTPS
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY")
API_URL = "https://api.deepseek.com/v1/chat/completions"
MONGODB_URI = os.environ.get("MONGODB_URI")
JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY")
EMAIL_SENDER = os.environ.get("EMAIL_SENDER")
EMAIL_FROM = os.environ.get("EMAIL_FROM")
RESEND_API_KEY = os.environ.get("RESEND_API_KEY")
RESEND_API_URL = "https://api.resend.com/emails"

# ===== 延遲連Mongo，減少開機RAM消耗 =====
client = None
db = None
dream_col = None
user_col = None
verify_col = None


class ServiceUnavailable(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def json_body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


PROTECTED_SUPER_ADMIN_EMAILS = {
    "leezhixing117@gmail.com",
    "mysticblaza@gmail.com",
}
ALLOWED_MEMBER_ROLES = {"free", "paid", "admin", "super_admin"}


def normalize_email(email):
    return str(email or "").strip().lower()


def is_protected_super_admin_email(email):
    return normalize_email(email) in PROTECTED_SUPER_ADMIN_EMAILS


def display_member_role(role):
    if not role or role == "user":
        return "free"
    return role


def public_user(user):
    if not user:
        return None
    star_coins = user.get("star_coins", 0)
    email = user.get("email", "")
    payload = {
        "_id": str(user["_id"]),
        "email": email,
        "star_coins": star_coins,
        "stars": star_coins,
        "displayName": user.get("displayName") or (email.split("@")[0] if email else ""),
        "role": user.get("role", "user"),
    }
    if user.get("createdAt") is not None:
        payload["createdAt"] = user.get("createdAt")
    return payload


def admin_user_payload(user):
    if not user:
        return None
    email = user.get("email", "")
    return {
        "id": str(user["_id"]),
        "email": email,
        "displayName": user.get("displayName") or (email.split("@")[0] if email else ""),
        "role": display_member_role(user.get("role")),
        "star_coins": user.get("star_coins", 0),
    }


def parse_object_id(value):
    try:
        return ObjectId(value)
    except Exception:
        return None


def issue_token(user):
    if not JWT_SECRET_KEY:
        raise ServiceUnavailable("伺服器未設定登入密鑰")
    return jwt.encode(
        {"user_id": str(user["_id"]), "email": user["email"]},
        JWT_SECRET_KEY,
        algorithm="HS256"
    )


def verify_password(password, stored_hash):
    if not password or not stored_hash:
        return False
    if isinstance(stored_hash, bytes):
        stored_hash = stored_hash.decode("utf-8")
    try:
        return pwd_context.verify(password, stored_hash)
    except Exception:
        return False


def get_db_collections():
    global client, db, dream_col, user_col, verify_col
    if not MONGODB_URI:
        raise ServiceUnavailable("伺服器未設定資料庫")
    if client is None:
        try:
            client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=8000)
            db = client["dreamofwisdom"]
            dream_col = db["dream_records"]
            user_col = db["users"]
            verify_col = db["verify_codes"]
        except Exception:
            client = None
            db = None
            dream_col = None
            user_col = None
            verify_col = None
            raise ServiceUnavailable("資料庫暫時無法連線")
    return dream_col, user_col, verify_col


@app.errorhandler(ServiceUnavailable)
def handle_service_unavailable(err):
    return jsonify({"message": err.message}), 503


@app.errorhandler(Exception)
def handle_unexpected_error(err):
    if isinstance(err, HTTPException):
        return err
    app.logger.exception("Unhandled backend error")
    return jsonify({"message": "伺服器暫時無法處理請求"}), 500


# ========== 共用工具｜日後分拆AUTH服務都要複製 ==========
def token_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify({"message": "缺少Bearer Token"}), 401
        token = auth_header.split(" ")[1]
        try:
            payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=["HS256"])
            current_user_id = payload["user_id"]
        except jwt.ExpiredSignatureError:
            return jsonify({"message": "Token已過期"}), 401
        except Exception:
            return jsonify({"message": "Token無效"}), 401
        return func(current_user_id, *args, **kwargs)
    return wrapper


def super_admin_required(func):
    @wraps(func)
    def wrapper(current_user_id, *args, **kwargs):
        _, users, _ = get_db_collections()
        actor_id = parse_object_id(current_user_id)
        if actor_id is None:
            return jsonify({"message": "用戶不存在"}), 404
        try:
            actor = users.find_one({"_id": actor_id}, {"password_hash": 0, "password": 0})
        except PyMongoError:
            raise ServiceUnavailable("資料庫暫時無法連線")
        if not actor:
            return jsonify({"message": "用戶不存在"}), 404
        # Authorization uses the stored role, never a client-supplied role header.
        if actor.get("role") != "super_admin":
            return jsonify({"message": "只有高級管理員可以管理會員"}), 403
        return func(current_user_id, actor, *args, **kwargs)
    return token_required(wrapper)
# ====================================================================


# ========== AUTH模組｜之後整段cut去DreamofWisdom-Auth ==========
def email_from_address():
    return (EMAIL_FROM or EMAIL_SENDER or "").strip()


def send_email(to_email, code):
    from_addr = email_from_address()
    if not RESEND_API_KEY or not from_addr:
        raise ServiceUnavailable("伺服器未設定電郵")
    payload = {
        "from": from_addr,
        "to": [to_email],
        "subject": "DreamOfWisdom 驗證碼",
        "text": f"你的DreamOfWisdom驗證碼：{code}\n有效期15分鐘",
    }
    print("[Resend嘗試寄信]")
    try:
        resp = requests.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {RESEND_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
    except requests.RequestException:
        print("[Resend失敗] 網絡錯誤")
        raise
    if resp.status_code not in (200, 201):
        print("[Resend失敗]", resp.status_code)
        raise RuntimeError("Resend send failed")
    print("[Resend成功] 已寄出驗證碼")


@app.route("/api/send-register-code", methods=["POST"])
def send_register_code():
    _, user_col, verify_col = get_db_collections()
    data = json_body()
    email = str(data.get("email", "")).strip().lower()
    password = data.get("password", "") or ""
    display_name = str(data.get("displayName", "")).strip()
    if not email or len(password) < 6:
        return jsonify({"message": "電郵必填，密碼最少6位"}), 400
    try:
        if user_col.find_one({"email": email}):
            return jsonify({"message": "此電郵已經註冊"}), 400
        code = str(random.randint(100000, 999999))
        expire = datetime.utcnow().timestamp() + 15 * 60
        verify_col.delete_many({"email": email, "type": "register"})
        pending = {
            "email": email,
            "code": code,
            "expire": expire,
            "type": "register",
            "password_hash": pwd_context.hash(password),
        }
        if display_name:
            pending["displayName"] = display_name
        verify_col.insert_one(pending)
        try:
            send_email(email, code)
        except ServiceUnavailable:
            verify_col.delete_many({"email": email, "type": "register"})
            raise
        except Exception:
            verify_col.delete_many({"email": email, "type": "register"})
            print("[send_register_code 錯誤] 發送電郵失敗")
            return jsonify({"message": "發送電郵失敗，檢查電郵設定"}), 500
        return jsonify({"message": "驗證碼已發送到你的電郵"})
    except ServiceUnavailable:
        raise
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")


@app.route("/api/verify-register", methods=["POST"])
def verify_register():
    _, user_col, verify_col = get_db_collections()
    data = json_body()
    email = str(data.get("email", "")).strip().lower()
    code = str(data.get("code", "")).strip()
    try:
        item = verify_col.find_one({"email": email, "code": code, "type": "register"})
        if not item or datetime.utcnow().timestamp() > item["expire"]:
            return jsonify({"message": "驗證碼無效或已過期"}), 400
        if user_col.find_one({"email": email}):
            verify_col.delete_one({"_id": item["_id"]})
            return jsonify({"message": "此電郵已經註冊"}), 400
        hash_pw = item.get("password_hash")
        if not hash_pw and item.get("password"):
            hash_pw = pwd_context.hash(item["password"])
        if not hash_pw:
            return jsonify({"message": "驗證碼無效或已過期"}), 400
        display_name = str(data.get("displayName") or item.get("displayName") or "").strip()
        user_doc = {
            "email": email,
            "password_hash": hash_pw,
            "star_coins": 6,
            "createdAt": datetime.utcnow()
        }
        if display_name:
            user_doc["displayName"] = display_name
        inserted = user_col.insert_one(user_doc)
        verify_col.delete_one({"_id": item["_id"]})
        user_doc["_id"] = inserted.inserted_id
        token = issue_token(user_doc)
        user_payload = public_user(user_doc)
        return jsonify({
            "message": "註冊成功，可以登入",
            "token": token,
            "email": email,
            "star_coins": 6,
            "user": user_payload
        })
    except ServiceUnavailable:
        raise
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")


@app.route("/api/login", methods=["POST"])
def login():
    _, user_col, _ = get_db_collections()
    data = json_body()
    email = str(data.get("email", "")).strip().lower()
    password = data.get("password", "") or ""
    try:
        user = user_col.find_one({"email": email})
        if not user or not verify_password(password, user.get("password_hash")):
            return jsonify({"message": "電郵或密碼錯誤"}), 401
        token = issue_token(user)
        user_payload = public_user(user)
        return jsonify({
            "token": token,
            "email": user["email"],
            "star_coins": user.get("star_coins", 0),
            "message": "登入成功",
            "user": user_payload
        })
    except ServiceUnavailable:
        raise
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")


@app.route("/api/me", methods=["GET"])
@token_required
def get_me(current_user_id):
    _, user_col, _ = get_db_collections()
    try:
        u = user_col.find_one({"_id": ObjectId(current_user_id)}, {"password_hash": 0, "password": 0})
    except Exception:
        return jsonify({"message": "用戶不存在"}), 404
    if not u:
        return jsonify({"message": "用戶不存在"}), 404
    u.pop("password_hash", None)
    u.pop("password", None)
    user_payload = public_user(u)
    response = dict(user_payload)
    response["user"] = user_payload
    return jsonify(response)


@app.route("/api/send-reset-code", methods=["POST"])
def send_reset_code():
    _, user_col, verify_col = get_db_collections()
    data = json_body()
    email = str(data.get("email", "")).strip().lower()
    try:
        user = user_col.find_one({"email": email})
        if not user:
            return jsonify({"message": "該電郵未有註冊"}), 400
        code = str(random.randint(100000, 999999))
        expire = datetime.utcnow().timestamp() + 15 * 60
        verify_col.delete_many({"email": email, "type": "reset"})
        verify_col.insert_one({"email": email, "code": code, "expire": expire, "type": "reset"})
        try:
            send_email(email, code)
        except ServiceUnavailable:
            verify_col.delete_many({"email": email, "type": "reset"})
            raise
        except Exception:
            verify_col.delete_many({"email": email, "type": "reset"})
            print("[send_reset_code 錯誤] 發送電郵失敗")
            return jsonify({"message": "發送電郵失敗"}), 500
        return jsonify({"message": "重設密碼驗證碼已發送"})
    except ServiceUnavailable:
        raise
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")


@app.route("/api/reset-password", methods=["POST"])
@app.route("/api/verify-reset-password", methods=["POST"])
def reset_password():
    _, user_col, verify_col = get_db_collections()
    data = json_body()
    email = str(data.get("email", "")).strip().lower()
    code = str(data.get("code", "")).strip()
    new_pw = data.get("newPassword", "") or ""
    if len(new_pw) < 6:
        return jsonify({"message": "密碼最少6位"}), 400
    try:
        item = verify_col.find_one({"email": email, "code": code, "type": "reset"})
        if not item or datetime.utcnow().timestamp() > item["expire"]:
            return jsonify({"message": "驗證碼無效或過期"}), 400
        hash_pw = pwd_context.hash(new_pw)
        user_col.update_one({"email": email}, {"$set": {"password_hash": hash_pw}, "$unset": {"password": ""}})
        verify_col.delete_one({"_id": item["_id"]})
        return jsonify({"message": "密碼重設成功"})
    except ServiceUnavailable:
        raise
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")


@app.route("/api/test-email", methods=["GET"])
def test_email():
    return jsonify({"message": "此測試接口已停用"}), 404


@app.route("/api/admin/users", methods=["GET"])
@super_admin_required
def admin_list_users(current_user_id, actor):
    _, users, _ = get_db_collections()
    try:
        docs = list(users.find({}, {"password_hash": 0, "password": 0}))
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    return jsonify({"users": [admin_user_payload(doc) for doc in docs]})


@app.route("/api/admin/users/<user_id>/role", methods=["PUT", "PATCH"])
@super_admin_required
def admin_update_user_role(current_user_id, actor, user_id):
    _, users, _ = get_db_collections()
    target_id = parse_object_id(user_id)
    if target_id is None:
        return jsonify({"message": "ID格式錯誤"}), 400
    data = json_body()
    new_role = data.get("role")
    if new_role not in ALLOWED_MEMBER_ROLES:
        return jsonify({"message": "會員等級無效"}), 400
    try:
        target = users.find_one({"_id": target_id}, {"password_hash": 0, "password": 0})
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    if not target:
        return jsonify({"message": "用戶不存在"}), 404
    if is_protected_super_admin_email(target.get("email")) and new_role != "super_admin":
        return jsonify({"message": "不能降低指定高級管理員的會員等級"}), 403
    try:
        users.update_one({"_id": target_id}, {"$set": {"role": new_role}})
        updated = users.find_one({"_id": target_id}, {"password_hash": 0, "password": 0})
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    return jsonify({
        "message": "會員等級已更新",
        "user": admin_user_payload(updated)
    })


@app.route("/api/admin/users/<user_id>", methods=["DELETE"])
@super_admin_required
def admin_delete_user(current_user_id, actor, user_id):
    _, users, _ = get_db_collections()
    target_id = parse_object_id(user_id)
    if target_id is None:
        return jsonify({"message": "ID格式錯誤"}), 400
    if str(target_id) == str(actor.get("_id")) or str(user_id) == str(current_user_id):
        return jsonify({"message": "不能刪除自己的帳戶"}), 403
    try:
        target = users.find_one({"_id": target_id}, {"password_hash": 0, "password": 0})
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    if not target:
        return jsonify({"message": "用戶不存在"}), 404
    if is_protected_super_admin_email(target.get("email")):
        return jsonify({"message": "不能刪除指定高級管理員帳戶"}), 403
    try:
        result = users.delete_one({"_id": target_id})
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    if result.deleted_count == 0:
        return jsonify({"message": "用戶不存在"}), 404
    return jsonify({"message": "會員已刪除", "id": str(target_id)})
# ====================================================================


def extract_report_text(deepseek_json):
    try:
        return deepseek_json["choices"][0]["message"]["content"]
    except Exception:
        return ""


def build_analyze_user_content(dream_content, quiz_answers):
    if not quiz_answers:
        return dream_content
    if isinstance(quiz_answers, dict):
        answer_lines = [f"{key}: {value}" for key, value in quiz_answers.items() if value]
        answers_text = "\n".join(answer_lines)
    else:
        answers_text = str(quiz_answers)
    if not answers_text:
        return dream_content
    return f"{dream_content}\n\n補充回答：\n{answers_text}"


# ========== DREAM主模組｜永久留係dream-api後端 ==========
@app.route("/api/analyze", methods=["POST"])
def analyze_dream():
    data = json_body()
    dream_content = data.get("dreamContent")
    if not dream_content:
        return jsonify({"message": "請輸入夢境內容"}), 400
    if not DEEPSEEK_API_KEY:
        raise ServiceUnavailable("伺服器未設定解夢服務")

    quiz_answers = data.get("quizAnswers") or data.get("answers")
    messages = [
        {
            "role": "system",
            "content": "你係專業解夢師，融合四大心理學派（精神分析、榮格、認知、完形），溫和療癒，輸出清晰結構化解夢報告"
        },
        {"role": "user", "content": build_analyze_user_content(dream_content, quiz_answers)}
    ]
    payload = {
        "model": "deepseek-chat",
        "messages": messages,
        "temperature": 0.7
    }
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json"
    }
    try:
        resp = requests.post(API_URL, headers=headers, json=payload, timeout=30)
    except requests.RequestException:
        return jsonify({"message": "DeepSeek API錯誤"}), 502
    if resp.status_code != 200:
        print("[analyze] DeepSeek API錯誤", resp.status_code)
        return jsonify({"message": "DeepSeek API錯誤"}), 502
    result = resp.json()
    report = extract_report_text(result)
    if isinstance(result, dict):
        result = dict(result)
        result["report"] = report
        result["deepReport"] = report
    return jsonify(result)


@app.route("/api/dream-record", methods=["POST"])
@token_required
def save_dream_record(current_user_id):
    dream_col, _, _ = get_db_collections()
    data = json_body()
    analysis = data.get("analysis")
    if analysis in (None, ""):
        analysis = data.get("basicReport") or data.get("deepReport") or ""
    record = {
        "user_id": current_user_id,
        "dreamContent": data.get("dreamContent", ""),
        "analysis": analysis,
        "tags": data.get("tags", []),
        "createdAt": datetime.utcnow()
    }
    try:
        res = dream_col.insert_one(record)
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    return jsonify({
        "_id": str(res.inserted_id),
        "message": "儲存成功"
    }), 201


@app.route("/api/dream-records", methods=["GET"])
@token_required
def get_dream_records(current_user_id):
    dream_col, _, _ = get_db_collections()
    try:
        records = list(dream_col.find({"user_id": current_user_id}).sort("createdAt", -1))
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    for r in records:
        r["_id"] = str(r["_id"])
        r.pop("password_hash", None)
        r.pop("password", None)
    return jsonify(records)


@app.route("/api/dream-record/<record_id>", methods=["PUT"])
@token_required
def update_dream_record(current_user_id, record_id):
    dream_col, _, _ = get_db_collections()
    try:
        obj_id = ObjectId(record_id)
    except Exception:
        return jsonify({"message": "ID格式錯誤"}), 400
    data = json_body()
    analysis = data.get("analysis")
    if analysis is None:
        analysis = data.get("basicReport")
    update_data = {
        "dreamContent": data.get("dreamContent"),
        "analysis": analysis,
        "tags": data.get("tags", []),
        "updatedAt": datetime.utcnow()
    }
    try:
        result = dream_col.update_one(
            {"_id": obj_id, "user_id": current_user_id},
            {"$set": update_data}
        )
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    if result.matched_count == 0:
        return jsonify({"message": "記錄不存在或者唔屬於你"}), 404
    return jsonify({"message": "更新成功"})


@app.route("/api/dream-record/<record_id>", methods=["DELETE"])
@token_required
def delete_dream_record(current_user_id, record_id):
    dream_col, _, _ = get_db_collections()
    try:
        obj_id = ObjectId(record_id)
    except Exception:
        return jsonify({"message": "ID格式錯誤"}), 400
    try:
        result = dream_col.delete_one({"_id": obj_id, "user_id": current_user_id})
    except PyMongoError:
        raise ServiceUnavailable("資料庫暫時無法連線")
    if result.deleted_count == 0:
        return jsonify({"message": "記錄不存在或者唔屬於你"}), 404
    return jsonify({"message": "刪除成功"})
# ====================================================================


@app.route("/", methods=["GET"])
def root():
    return jsonify({"msg": "Dream API is running"})


if __name__ == "__main__":
    app.run(debug=False, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))

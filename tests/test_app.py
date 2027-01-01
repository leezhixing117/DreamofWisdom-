import importlib
import os
from datetime import datetime
from unittest.mock import Mock, patch

import mongomock
import pytest


@pytest.fixture
def appmod(monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.setenv("EMAIL_SENDER", "noreply@example.com")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")

    import app as module
    importlib.reload(module)

    mongo = mongomock.MongoClient()
    module.client = mongo
    module.db = mongo["dreamofwisdom"]
    module.dream_col = module.db["dream_records"]
    module.user_col = module.db["users"]
    module.verify_col = module.db["verify_codes"]
    module.MONGODB_URI = "mongodb://localhost:27017"
    module.JWT_SECRET_KEY = "test-secret-key"
    module.DEEPSEEK_API_KEY = "test-deepseek-key"
    module.EMAIL_SENDER = "noreply@example.com"
    module.EMAIL_FROM = None
    module.RESEND_API_KEY = "re_test_key"
    return module


@pytest.fixture
def client(appmod):
    return appmod.app.test_client()


def auth_header(token):
    return {"Authorization": f"Bearer {token}"}


def test_root_and_me_without_token(client):
    root = client.get("/")
    assert root.status_code == 200
    assert root.get_json()["msg"] == "Dream API is running"

    me = client.get("/api/me")
    assert me.status_code == 401
    assert "Token" in me.get_json()["message"]


def test_analyze_empty_body_is_400_without_mongo(client, appmod):
    appmod.MONGODB_URI = None
    appmod.client = None
    response = client.post("/api/analyze", json={})
    assert response.status_code == 400
    assert response.get_json()["message"] == "請輸入夢境內容"


def test_login_missing_mongo_returns_json_503(client, appmod):
    appmod.MONGODB_URI = None
    appmod.client = None
    response = client.post("/api/login", json={"email": "a@example.com", "password": "secret12"})
    assert response.status_code == 503
    assert response.is_json
    assert "資料庫" in response.get_json()["message"]


def test_register_login_me_and_no_plaintext_password(client, appmod):
    with patch.object(appmod, "send_email") as send_email:
        send_email.return_value = None
        send = client.post("/api/send-register-code", json={
            "email": "User@Example.com",
            "password": "secret12",
            "displayName": "夢友"
        })
    assert send.status_code == 200
    pending = appmod.verify_col.find_one({"email": "user@example.com", "type": "register"})
    assert pending is not None
    assert "password" not in pending
    assert pending["password_hash"]
    assert pending["password_hash"] != "secret12"
    code = pending["code"]
    assert code not in send.get_data(as_text=True)

    verify = client.post("/api/verify-register", json={
        "email": "user@example.com",
        "code": code,
        "displayName": "夢友"
    })
    assert verify.status_code == 200
    body = verify.get_json()
    assert body["token"]
    assert body["user"]["email"] == "user@example.com"
    stored = appmod.user_col.find_one({"email": "user@example.com"})
    assert "password" not in stored
    assert stored["password_hash"] != "secret12"
    assert stored["star_coins"] == 3
    assert "createdAt" in stored

    login = client.post("/api/login", json={"email": "user@example.com", "password": "secret12"})
    assert login.status_code == 200
    login_body = login.get_json()
    assert login_body["token"]
    assert login_body["user"]["email"] == "user@example.com"
    assert "password_hash" not in login_body
    assert "password" not in login_body

    me = client.get("/api/me", headers=auth_header(login_body["token"]))
    assert me.status_code == 200
    me_body = me.get_json()
    assert me_body["email"] == "user@example.com"
    assert me_body["user"]["email"] == "user@example.com"
    assert "password_hash" not in me_body
    assert "password" not in me_body


def test_login_user_without_password_hash_is_401(client, appmod):
    appmod.user_col.insert_one({
        "email": "legacy@example.com",
        "star_coins": 6,
        "createdAt": datetime.utcnow()
    })
    response = client.post("/api/login", json={"email": "legacy@example.com", "password": "secret12"})
    assert response.status_code == 401
    assert response.get_json()["message"] == "電郵或密碼錯誤"


def test_analyze_returns_report_and_keeps_deepseek_payload(client, appmod):
    fake = Mock()
    fake.status_code = 200
    fake.json.return_value = {
        "id": "chatcmpl-1",
        "choices": [{"message": {"content": "這是解夢報告"}}]
    }
    with patch.object(appmod.requests, "post", return_value=fake) as post:
        response = client.post("/api/analyze", json={"dreamContent": "我夢見自己在舊學校走廊找課室"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["report"] == "這是解夢報告"
    assert body["deepReport"] == "這是解夢報告"
    assert body["choices"][0]["message"]["content"] == "這是解夢報告"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-deepseek-key"


def test_analyze_missing_deepseek_key_is_503(client, appmod):
    appmod.DEEPSEEK_API_KEY = None
    response = client.post("/api/analyze", json={"dreamContent": "我夢見自己在舊學校走廊找課室"})
    assert response.status_code == 503
    assert "解夢" in response.get_json()["message"]


def test_save_accepts_basic_report_and_stores_analysis(client, appmod):
    user_id = appmod.user_col.insert_one({
        "email": "saver@example.com",
        "password_hash": appmod.pwd_context.hash("secret12"),
        "star_coins": 6,
        "createdAt": datetime.utcnow()
    }).inserted_id
    token = appmod.issue_token({"_id": user_id, "email": "saver@example.com"})
    response = client.post("/api/dream-record", json={
        "dreamContent": "我夢見自己在舊學校走廊找課室",
        "basicReport": "初步報告"
    }, headers=auth_header(token))
    assert response.status_code == 201
    stored = appmod.dream_col.find_one({"user_id": str(user_id)})
    assert stored["dreamContent"] == "我夢見自己在舊學校走廊找課室"
    assert stored["analysis"] == "初步報告"
    assert "createdAt" in stored


def test_reset_password_alias_and_hashed_update(client, appmod):
    appmod.user_col.insert_one({
        "email": "reset@example.com",
        "password_hash": appmod.pwd_context.hash("oldpass1"),
        "star_coins": 6,
        "createdAt": datetime.utcnow()
    })
    with patch.object(appmod, "send_email"):
        send = client.post("/api/send-reset-code", json={"email": "reset@example.com"})
    assert send.status_code == 200
    pending = appmod.verify_col.find_one({"email": "reset@example.com", "type": "reset"})
    response = client.post("/api/verify-reset-password", json={
        "email": "reset@example.com",
        "code": pending["code"],
        "newPassword": "newpass1"
    })
    assert response.status_code == 200
    stored = appmod.user_col.find_one({"email": "reset@example.com"})
    assert stored["password_hash"] != "newpass1"
    assert appmod.pwd_context.verify("newpass1", stored["password_hash"])


def test_test_email_endpoint_disabled(client):
    response = client.get("/api/test-email")
    assert response.status_code == 404


def _resend_ok():
    fake = Mock()
    fake.status_code = 200
    fake.json.return_value = {"id": "email_123"}
    return fake


def test_send_email_uses_resend_https(appmod):
    with patch.object(appmod.requests, "post", return_value=_resend_ok()) as post:
        appmod.send_email("newuser@example.com", "123456")
    assert post.call_count == 1
    args, kwargs = post.call_args
    assert args[0] == "https://api.resend.com/emails"
    assert kwargs["headers"]["Authorization"] == "Bearer re_test_key"
    assert kwargs["json"]["from"] == "noreply@example.com"
    assert kwargs["json"]["to"] == ["newuser@example.com"]
    assert "123456" in kwargs["json"]["text"]
    assert kwargs["timeout"] == 15


def test_register_code_sends_via_resend_and_keeps_hashed_password(client, appmod):
    with patch.object(appmod.requests, "post", return_value=_resend_ok()) as post:
        send = client.post("/api/send-register-code", json={
            "email": "fresh@example.com",
            "password": "secret12",
            "displayName": "新用戶"
        })
    assert send.status_code == 200
    assert send.get_json()["message"] == "驗證碼已發送到你的電郵"
    assert post.call_args.kwargs["json"]["to"] == ["fresh@example.com"]
    pending = appmod.verify_col.find_one({"email": "fresh@example.com", "type": "register"})
    assert pending is not None
    assert "password" not in pending
    assert pending["password_hash"] != "secret12"
    assert pending["code"] not in send.get_data(as_text=True)


def test_register_code_resend_failure_returns_json_500_and_clears_pending(client, appmod):
    fake = Mock()
    fake.status_code = 403
    with patch.object(appmod.requests, "post", return_value=fake):
        send = client.post("/api/send-register-code", json={
            "email": "blocked@example.com",
            "password": "secret12"
        })
    assert send.status_code == 500
    assert send.is_json
    assert send.get_json()["message"] == "發送電郵失敗，檢查電郵設定"
    assert appmod.verify_col.find_one({"email": "blocked@example.com", "type": "register"}) is None


def test_register_missing_resend_key_returns_503(client, appmod):
    appmod.RESEND_API_KEY = None
    send = client.post("/api/send-register-code", json={
        "email": "nokey@example.com",
        "password": "secret12"
    })
    assert send.status_code == 503
    assert send.get_json()["message"] == "伺服器未設定電郵"
    assert appmod.verify_col.find_one({"email": "nokey@example.com", "type": "register"}) is None


def test_reset_code_uses_same_resend_path(client, appmod):
    appmod.user_col.insert_one({
        "email": "reset2@example.com",
        "password_hash": appmod.pwd_context.hash("oldpass1"),
        "star_coins": 6,
        "createdAt": datetime.utcnow()
    })
    with patch.object(appmod.requests, "post", return_value=_resend_ok()) as post:
        send = client.post("/api/send-reset-code", json={"email": "reset2@example.com"})
    assert send.status_code == 200
    assert send.get_json()["message"] == "重設密碼驗證碼已發送"
    assert post.call_args.args[0] == "https://api.resend.com/emails"
    assert post.call_args.kwargs["json"]["to"] == ["reset2@example.com"]
    pending = appmod.verify_col.find_one({"email": "reset2@example.com", "type": "reset"})
    assert pending is not None
    assert pending["code"] not in send.get_data(as_text=True)


def test_reset_code_resend_failure_returns_json_500(client, appmod):
    appmod.user_col.insert_one({
        "email": "resetfail@example.com",
        "password_hash": appmod.pwd_context.hash("oldpass1"),
        "star_coins": 6,
        "createdAt": datetime.utcnow()
    })
    fake = Mock()
    fake.status_code = 401
    with patch.object(appmod.requests, "post", return_value=fake):
        send = client.post("/api/send-reset-code", json={"email": "resetfail@example.com"})
    assert send.status_code == 500
    assert send.get_json()["message"] == "發送電郵失敗"
    assert appmod.verify_col.find_one({"email": "resetfail@example.com", "type": "reset"}) is None


def test_email_from_overrides_sender(appmod):
    appmod.EMAIL_FROM = "DreamOfWisdom <codes@example.com>"
    with patch.object(appmod.requests, "post", return_value=_resend_ok()) as post:
        appmod.send_email("newuser@example.com", "654321")
    assert post.call_args.kwargs["json"]["from"] == "DreamOfWisdom <codes@example.com>"


def test_existing_email_register_does_not_send(client, appmod):
    appmod.user_col.insert_one({
        "email": "taken@example.com",
        "password_hash": appmod.pwd_context.hash("secret12"),
        "star_coins": 6,
        "createdAt": datetime.utcnow()
    })
    with patch.object(appmod.requests, "post") as post:
        send = client.post("/api/send-register-code", json={
            "email": "taken@example.com",
            "password": "secret12"
        })
    assert send.status_code == 400
    assert send.get_json()["message"] == "此電郵已經註冊"
    post.assert_not_called()


SUPER_ADMIN_A = "leezhixing117@gmail.com"
SUPER_ADMIN_B = "mysticblaza@gmail.com"


def insert_user(appmod, email, role=None, star_coins=6, display_name=None, password="secret12"):
    doc = {
        "email": email,
        "password_hash": appmod.pwd_context.hash(password),
        "star_coins": star_coins,
        "createdAt": datetime.utcnow(),
    }
    if role is not None:
        doc["role"] = role
    if display_name:
        doc["displayName"] = display_name
    inserted = appmod.user_col.insert_one(doc)
    doc["_id"] = inserted.inserted_id
    return doc


def login_token(client, email, password="secret12"):
    response = client.post("/api/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return response.get_json()["token"]


def test_admin_users_require_token(client):
    listed = client.get("/api/admin/users")
    assert listed.status_code == 401
    updated = client.put("/api/admin/users/abc/role", json={"role": "paid"})
    assert updated.status_code == 401
    deleted = client.delete("/api/admin/users/abc")
    assert deleted.status_code == 401


def test_non_super_admin_cannot_manage_members(client, appmod):
    member = insert_user(appmod, "member@example.com", role="paid")
    admin = insert_user(appmod, "admin@example.com", role="admin")
    target = insert_user(appmod, "target@example.com", role="free")
    member_token = login_token(client, "member@example.com")
    admin_token = login_token(client, "admin@example.com")

    for token in (member_token, admin_token):
        headers = auth_header(token)
        headers["X-Role"] = "super_admin"
        listed = client.get("/api/admin/users", headers=headers)
        assert listed.status_code == 403
        updated = client.patch(
            f"/api/admin/users/{target['_id']}/role",
            json={"role": "admin"},
            headers=headers,
        )
        assert updated.status_code == 403
        deleted = client.delete(f"/api/admin/users/{target['_id']}", headers=headers)
        assert deleted.status_code == 403

    stored = appmod.user_col.find_one({"_id": target["_id"]})
    assert stored["role"] == "free"
    assert appmod.user_col.find_one({"_id": member["_id"]}) is not None
    assert appmod.user_col.find_one({"_id": admin["_id"]}) is not None


def test_super_admin_lists_real_users_without_secrets(client, appmod):
    insert_user(appmod, SUPER_ADMIN_A, role="super_admin", display_name="站長")
    insert_user(appmod, "legacy@example.com", star_coins=3)
    insert_user(appmod, "named@example.com", role="user", display_name="夢友", star_coins=9)
    token = login_token(client, SUPER_ADMIN_A)

    response = client.get("/api/admin/users", headers=auth_header(token))
    assert response.status_code == 200
    body = response.get_json()
    users = body["users"]
    assert len(users) == 3
    by_email = {item["email"]: item for item in users}

    legacy = by_email["legacy@example.com"]
    assert set(legacy.keys()) == {"id", "email", "displayName", "role", "star_coins"}
    assert legacy["role"] == "free"
    assert legacy["displayName"] == "legacy"
    assert legacy["star_coins"] == 3

    named = by_email["named@example.com"]
    assert named["role"] == "free"
    assert named["displayName"] == "夢友"
    assert named["star_coins"] == 9

    owner = by_email[SUPER_ADMIN_A]
    assert owner["role"] == "super_admin"
    assert owner["displayName"] == "站長"

    raw = response.get_data(as_text=True)
    assert "password_hash" not in raw
    assert "password" not in raw


def test_super_admin_can_change_member_role_and_store_chosen_value(client, appmod):
    insert_user(appmod, SUPER_ADMIN_B, role="super_admin")
    target = insert_user(appmod, "upgrade@example.com")
    token = login_token(client, SUPER_ADMIN_B)

    put_response = client.put(
        f"/api/admin/users/{target['_id']}/role",
        json={"role": "paid"},
        headers=auth_header(token),
    )
    assert put_response.status_code == 200
    put_body = put_response.get_json()
    assert put_body["user"]["role"] == "paid"
    assert put_body["user"]["id"] == str(target["_id"])
    assert "password_hash" not in put_body["user"]
    stored = appmod.user_col.find_one({"_id": target["_id"]})
    assert stored["role"] == "paid"
    assert stored["password_hash"]

    patch_response = client.patch(
        f"/api/admin/users/{target['_id']}/role",
        json={"role": "admin"},
        headers=auth_header(token),
    )
    assert patch_response.status_code == 200
    assert patch_response.get_json()["user"]["role"] == "admin"
    assert appmod.user_col.find_one({"_id": target["_id"]})["role"] == "admin"


def test_invalid_role_and_missing_user_are_rejected(client, appmod):
    insert_user(appmod, SUPER_ADMIN_A, role="super_admin")
    target = insert_user(appmod, "keep@example.com", role="free")
    token = login_token(client, SUPER_ADMIN_A)
    headers = auth_header(token)

    bad_role = client.put(
        f"/api/admin/users/{target['_id']}/role",
        json={"role": "user"},
        headers=headers,
    )
    assert bad_role.status_code == 400
    assert appmod.user_col.find_one({"_id": target["_id"]})["role"] == "free"

    missing = client.patch(
        "/api/admin/users/64b64b64b64b64b64b64b64b/role",
        json={"role": "paid"},
        headers=headers,
    )
    assert missing.status_code == 404

    bad_id = client.delete("/api/admin/users/not-an-id", headers=headers)
    assert bad_id.status_code == 400


def test_protected_super_admins_cannot_be_demoted_or_deleted(client, appmod):
    owner = insert_user(appmod, SUPER_ADMIN_A, role="super_admin")
    partner = insert_user(appmod, SUPER_ADMIN_B, role="super_admin")
    token = login_token(client, SUPER_ADMIN_A)
    headers = auth_header(token)

    demote_self = client.put(
        f"/api/admin/users/{owner['_id']}/role",
        json={"role": "admin"},
        headers=headers,
    )
    assert demote_self.status_code == 403
    demote_partner = client.patch(
        f"/api/admin/users/{partner['_id']}/role",
        json={"role": "free"},
        headers=headers,
    )
    assert demote_partner.status_code == 403
    delete_self = client.delete(f"/api/admin/users/{owner['_id']}", headers=headers)
    assert delete_self.status_code == 403
    delete_partner = client.delete(f"/api/admin/users/{partner['_id']}", headers=headers)
    assert delete_partner.status_code == 403

    assert appmod.user_col.find_one({"_id": owner["_id"]})["role"] == "super_admin"
    assert appmod.user_col.find_one({"_id": partner["_id"]})["role"] == "super_admin"


def test_super_admin_can_delete_other_member_but_not_self(client, appmod):
    actor = insert_user(appmod, "promoted@example.com", role="super_admin")
    target = insert_user(appmod, "remove-me@example.com", role="paid")
    token = login_token(client, "promoted@example.com")
    headers = auth_header(token)

    self_delete = client.delete(f"/api/admin/users/{actor['_id']}", headers=headers)
    assert self_delete.status_code == 403
    assert appmod.user_col.find_one({"_id": actor["_id"]}) is not None

    deleted = client.delete(f"/api/admin/users/{target['_id']}", headers=headers)
    assert deleted.status_code == 200
    assert deleted.get_json()["id"] == str(target["_id"])
    assert appmod.user_col.find_one({"_id": target["_id"]}) is None
    assert appmod.user_col.find_one({"email": "remove-me@example.com"}) is None


def test_login_still_defaults_missing_role_to_user(client, appmod):
    insert_user(appmod, "plain@example.com")
    response = client.post("/api/login", json={"email": "plain@example.com", "password": "secret12"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["user"]["role"] == "user"
    assert "password_hash" not in body
    assert "password" not in body["user"]

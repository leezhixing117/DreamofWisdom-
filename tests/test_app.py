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
    monkeypatch.setenv("EMAIL_PASS", "app-password")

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
    module.EMAIL_PASS = "app-password"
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
    assert stored["star_coins"] == 6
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

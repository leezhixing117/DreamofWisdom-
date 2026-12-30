# DreamofWisdom - dream-api（Flask後端）
Render 服務：dream-api
網址：https://dream-api-gfrb.onrender.com

## 功能
認證同解夢都留喺同一個 `app.py`，唔拆獨立 Auth 服務。
- 註冊 / 登入 / 忘記密碼（Resend 驗證碼電郵）
- DeepSeek AI 解夢分析：`POST /api/analyze`
- 夢境紀錄 CRUD：`/api/dream-record`、`/api/dream-records`
- 高級管理員會員管理（需登入 JWT，並以資料庫內 `role=super_admin` 授權）：
  - `GET /api/admin/users`
  - `PUT` 或 `PATCH /api/admin/users/<id>/role`
  - `DELETE /api/admin/users/<id>`

## 技術
Python + Flask + pymongo + passlib
主要檔案：
- app.py：主程式，所有API接口
- requirements.txt：Python依賴套件

## 環境變數（Render設定）
- MONGODB_URI：MongoDB Atlas連接字串
- JWT_SECRET_KEY：JWT簽署密鑰
- DEEPSEEK_API_KEY：DeepSeek AI金鑰
- RESEND_API_KEY：Resend API 金鑰（send-only 即可）
- EMAIL_SENDER：寄件地址。Resend 只接受已驗證網域上的地址；測試可用 `beth.t@example.com`，但只能寄到 Resend 帳戶本人電郵
- EMAIL_FROM：可選，若設定則優先作為寄件地址
- EMAIL_PASS：已不再用於寄信。Render free web service 封鎖對外 SMTP 埠 25、465、587

## CORS
允許來源：https://dreamofwisdom.com、https://www.dreamofwisdom.com

## 本地測試
```
pip install -r requirements.txt
pip install mongomock pytest
pytest -q
測試會 mock Resend，唔會寄真實電郵。
```

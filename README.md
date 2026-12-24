# DreamofWisdom - dream-api（Flask後端）
Render 服務：dream-api
網址：https://dream-api-gfrb.onrender.com

## 功能
認證同解夢都留喺同一個 `app.py`，唔拆獨立 Auth 服務。
- 註冊 / 登入 / 忘記密碼（SMTP 驗證碼）
- DeepSeek AI 解夢分析：`POST /api/analyze`
- 夢境紀錄 CRUD：`/api/dream-record`、`/api/dream-records`

## 技術
Python + Flask + pymongo + passlib
主要檔案：
- app.py：主程式，所有API接口
- requirements.txt：Python依賴套件

## 環境變數（Render設定）
- MONGODB_URI：MongoDB Atlas連接字串
- JWT_SECRET_KEY：JWT簽署密鑰
- DEEPSEEK_API_KEY：DeepSeek AI金鑰
- EMAIL_SENDER：Gmail 寄件帳號
- EMAIL_PASS：Gmail App Password

## CORS
允許來源：https://dreamofwisdom.com、https://www.dreamofwisdom.com

## 本地測試
```
pip install -r requirements.txt
pip install mongomock pytest
pytest -q
```

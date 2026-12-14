# TFT Analyzer

聯盟戰棋（Teamfight Tactics）個人戰績分析與賽後覆盤後端系統。

## 架構概覽

- **FastAPI**：非同步 REST API（內建 `/docs` Swagger 測試介面）
- **Riot TFT API Client**：內建非同步 Rate Limiter 與 `HTTP 429` 自動重試，並自動處理台灣伺服器（`TW2`：`account-v1` 走 `asia`、`tft-match-v1` 走 `sea`）區域路由
- **PostgreSQL 16 + Redis 7**：透過 Docker Compose 一鍵啟動，儲存玩家、對局原始 JSONB 與查詢快取

## 快速開始

### 1. 設定環境變數

複製範本並填入你在 [Riot Developer Portal](https://developer.riotgames.com/) 取得的 API Key：

```powershell
copy .env.example .env
```

> ⚠️ 請勿將 `.env` 提交至 Git（已加入 `.gitignore`）。

### 2. 安裝相依套件

```powershell
uv sync
```

### 3. 啟動資料庫與快取（PostgreSQL + Redis）

確認 Docker Desktop 正在執行後：

```powershell
docker compose up -d
```

### 4. 快速測試 Riot API 連線

```powershell
uv run python scripts/test_riot_api.py "你的RiotID" "你的Tag" --platform tw2 --count 5
```

### 5. 啟動 FastAPI 伺服器

```powershell
uv run uvicorn app.main:app --reload
```

開啟瀏覽器前往 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) 即可直接測試 API。

## 執行測試與程式碼檢查

```powershell
uv run pytest
uv run ruff check .
```

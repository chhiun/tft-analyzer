# TFT Analyzer

聯盟戰棋（Teamfight Tactics）個人戰績分析與賽後覆盤系統。

## 架構概覽

- **FastAPI 後端**：非同步 REST API（內建 `/docs` Swagger 測試介面）
- **Riot TFT API Client**：非同步雙視窗 Rate Limiter + `HTTP 429` 自動重試，並自動處理台灣伺服器（`TW2`：`account-v1` 走 `asia`、`tft-match-v1` 走 `sea`）區域路由
- **PostgreSQL 16**：儲存玩家、對局原始 `JSONB` 與參與者成績，支援**增量同步**（已抓過的對局自動跳過）
- **Riot Data Dragon 遊戲字典**：資料驅動設計，一鍵同步最新賽季繁體中文英雄／羈絆／裝備名稱與官方圖示
- **Redis 7 快取（Cache-Aside）**：加速個人總覽查詢（回傳 `X-Cache: HIT / MISS`），同步新對局時自動清除過期快取，並具備連線異常優雅降級
- **Streamlit 儀表板**：互動式戰績總覽、名次走勢圖、常用棋子／羈絆頭像與對局明細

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
uv run python scripts/init_db.py
uv run python scripts/sync_static_data.py --locale zh_TW
```

### 4. 啟動 FastAPI 後端

```powershell
uv run uvicorn app.main:app --port 8001 --reload
```

開啟 [http://127.0.0.1:8001/docs](http://127.0.0.1:8001/docs) 即可直接互動測試 API。

### 5. 啟動 Streamlit 視覺化儀表板（另開一個終端機）

```powershell
uv run streamlit run frontend/dashboard.py
```

開啟 [http://localhost:8501](http://localhost:8501) 即可查看你的戰績總覽與圖表！

## 執行測試與程式碼檢查

```powershell
uv run pytest
uv run ruff check .
```

## 開發路線圖（Roadmap）

- [x] **Phase 1 — 基礎後端與快取架構**
  - Riot TFT API 非同步 Client（雙視窗 Rate Limiter、429 重試、TW2 區域路由）
  - Docker Compose（PostgreSQL 16 + Redis 7）與增量同步入庫
  - Riot Data Dragon 繁體中文靜態字典（資料驅動、含官方圖示）
  - Redis Cache-Aside 快取層與同步時自動清除快取
  - Streamlit 初期互動儀表板與 GitHub Actions CI
- [x] **Phase 2A — 高分場數據引擎**
  - 排程收集台美服菁英～翡翠與追蹤高手對局（`tft-league-v1`，自動翻頁、分波斷點續傳、版本與分段標籤）
  - Bitmask + 倒排索引快速分群（2 萬+ 盤面 1.4 秒完成）、綜合評級（強度＋場次）與條件陣標籤、神器／轉職 Delta 分析
  - 遊戲內團隊規劃器陣容碼（v2 Team Planner Code）雙向編碼與解碼
- [x] **Phase 2B — 美版版本更新與熱補丁圖文整理器**
  - 定時監控美版 Riot 官網公告與熱補丁（Mid-Patch Updates）異動並寫入 `patch_releases` 時間表
  - 透過 `en_US ↔ zh_TW` 雙語字典對齊，自動配上繁中譯名與英雄／裝備／羈絆圖片並匯出 Markdown 報告
- [ ] **Phase 3 — 正式 Web 前端**
  - 升級為 React / Next.js + Tailwind CSS，打造互動式六角棋盤陣容規劃器與版本改動牆
- [ ] **Phase 4 — 本機視覺感知助手與 AI 覆盤**
  - 純螢幕截圖＋CV/OCR 紀錄每回合經濟、血量與陣容時間軸（不讀遊戲記憶體）
  - 依當前裝備／留牌即時推薦轉陣方向，並結合 LLM 產出賽後回合覆盤報告

# Stock RAG Project - 台股自動分析報告系統

每日/每週自動收集台股數據，透過本地 AI 模型產出專業級分析報告。

---

## 目錄

- [系統架構](#系統架構)
- [環境需求](#環境需求)
- [安裝步驟](#安裝步驟)
- [設定說明](#設定說明)
- [使用方式](#使用方式)
- [執行流程詳解](#執行流程詳解)
- [產出檔案說明](#產出檔案說明)
- [CSV 欄位定義](#csv-欄位定義)
- [Obsidian 整合](#obsidian-整合)
- [LINE Notify 設定](#line-notify-設定)
- [自動排程設定](#自動排程設定)
- [自訂與擴充](#自訂與擴充)
- [疑難排解](#疑難排解)
- [檔案結構](#檔案結構)

---

## 系統架構

```
┌─────────────────────────────────────────────────────────┐
│                    run_stock_report.bat                  │
│              （自動啟動 Ollama → 執行 Python）             │
└────────────────────────┬────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│                   auto_report.py                         │
│                                                         │
│  Phase 1：市場資料快取（7 個資料源）                        │
│  ┌──────────────┬──────────────┬─────────────────────┐  │
│  │ TWSE 官方 API │ FinMind API  │ DuckDuckGo + Jina   │  │
│  │              │              │                     │  │
│  │ - T86 法人    │ - 月營收      │ - 新聞搜尋           │  │
│  │ - MI_MARGN   │ - 歷史日K     │ - 文章爬取           │  │
│  │ - MI_INDEX   │  （上櫃 fallback）│ - 相關性過濾       │  │
│  │ - BWIBBU_d   │              │                     │  │
│  │ - STOCK_DAY  │              │                     │  │
│  └──────────────┴──────────────┴─────────────────────┘  │
│                         │                                │
│                         ▼                                │
│  Phase 2：並行新聞爬取 + 組合 context                       │
│                         │                                │
│                         ▼                                │
│  Phase 3：Ollama 本地 AI 生成報告                          │
│  ┌─────────────────────────────────────┐                │
│  │ qwen2.5:14b（RTX 5070 Ti 16GB）     │                │
│  │ 強制繁體中文 / temperature 0.3       │                │
│  └─────────────────────────────────────┘                │
│                         │                                │
│                         ▼                                │
│  Phase 4：CSV 記錄 + 快報摘要 + LINE 推送                  │
└─────────────────────────────────────────────────────────┘
                         │
              ┌──────────┼──────────┐
              ▼          ▼          ▼
        Daily_Reports/  signal_     LINE
        *.md            history.csv Notify
```

---

## 環境需求

| 項目 | 需求 |
|------|------|
| 作業系統 | Windows 10/11 |
| Python | 3.10+ |
| GPU | NVIDIA GPU 8GB+ VRAM（推薦 16GB）|
| RAM | 16GB+（推薦 32GB）|
| Ollama | v0.20+ |
| 網路 | 需連線（TWSE、FinMind、DuckDuckGo）|

### Python 套件

```
requests
ddgs
beautifulsoup4
```

> `groq` 和 `google-genai` 為舊版殘留，目前不使用。

---

## 安裝步驟

### 1. 安裝 Ollama

```powershell
winget install Ollama.Ollama
```

### 2. 下載 AI 模型

```powershell
ollama pull qwen2.5:14b
```

> 約 9GB，完全載入 16GB VRAM。若 VRAM 更大，可改用 `qwen2.5:32b`（約 20GB，品質更高）。

### 3. 安裝 Python 套件

```powershell
pip install requests ddgs beautifulsoup4
```

### 4. 確認檔案結構

```
D:\Stock_RAG_Project\
├── auto_report.py          # 主程式
├── run_stock_report.bat    # 啟動腳本
└── Daily_Reports\          # 報告輸出目錄（自動建立）
```

---

## 設定說明

所有設定集中在 `auto_report.py` 頂部：

```python
# ================= 設定區塊 =================
OLLAMA_URL   = "http://localhost:11434/api/chat"
OLLAMA_MODEL = "qwen2.5:14b"   # 可改 "qwen2.5:32b"
STOCK_LIST   = ["2330 台積電", "2454 聯發科", ...]  # 追蹤清單
NEWS_WORKERS = 3   # 同時搜尋幾支股票的新聞
JINA_WORKERS = 4   # 每支股票同時爬幾篇文章
```

```python
LINE_NOTIFY_TOKEN = ""  # 填入 LINE Notify Token，空字串則不發送
```

### 新增/移除股票

直接編輯 `STOCK_LIST`，格式為 `"代碼 名稱"`：

```python
STOCK_LIST = [
    "2330 台積電",
    "2454 聯發科",
    "9999 新股票",    # 新增這行即可
]
```

上市股和上櫃股都支援，系統會自動判斷。

### 切換模型

```python
OLLAMA_MODEL = "qwen2.5:14b"    # 預設，速度快
OLLAMA_MODEL = "qwen2.5:32b"    # 品質高，速度慢（需 20GB+ VRAM 或 CPU offload）
```

---

## 使用方式

### 手動執行

```powershell
cd D:\Stock_RAG_Project
python auto_report.py
```

或直接雙擊 `run_stock_report.bat`。

### 模式判斷

程式根據**星期幾**自動決定模式：

| 星期 | 模式 | 報告類型 |
|------|------|---------|
| 一 | weekly | 深度基本面週報（6 大面向） |
| 二~五 | daily | 每日動態雷達（7 大面向 + 操作建議） |
| 六~日 | - | 不執行 |

---

## 執行流程詳解

### Phase 1：市場資料快取（~70 秒）

一次性從 7 個資料源抓取全市場數據，建成 dict 快取。後續 21 支股票直接查表，不重複呼叫 API。

| # | 資料源 | API | 內容 | 呼叫次數 |
|---|--------|-----|------|---------|
| 1 | TWSE T86 | `/fund/T86` | 外資/投信/自營商買賣超（當日） | 2 |
| 2 | TWSE T86 x4 | `/fund/T86` | 三大法人近 5 日累計 | 4 |
| 3 | TWSE MI_MARGN | `/marginTrading/MI_MARGN` | 融資融券/散戶情緒 | 2 |
| 4 | TWSE MI_INDEX | `/afterTrading/MI_INDEX` | 開高低收/成交量/本益比/大盤漲跌家數 | 2 |
| 5 | TWSE BWIBBU_d | `/afterTrading/BWIBBU_d` | 殖利率/PBR/本益比 | 1 |
| 6 | TWSE STOCK_DAY | `/afterTrading/STOCK_DAY` | 60 天歷史日 K（上市股） | ~63 |
| 6b | FinMind | `TaiwanStockPrice` | 歷史日 K（上櫃股 fallback） | 視需要 |
| 7 | FinMind | `TaiwanStockMonthRevenue` | 14 個月營收（算 MoM/YoY） | 21 |

**技術指標自動計算**：MA5/10/20/60、RSI(14)、量比、20日乖離率、20日高低點、5日漲跌幅、均線多空排列。

**TWSE 節流機制**：所有 TWSE 呼叫經過 `twse_lock`，每次間隔 0.4 秒，避免被封 IP。

**自動 fallback**：若當日尚未公布（盤後 18:30 前），自動改抓前一交易日。

### Phase 2：並行新聞爬取（~2 分鐘）

```
3 個 worker 同時處理不同股票
  └── DuckDuckGo News 搜尋（最多 8 篇）
        ├── daily: "{公司} 最新消息 OR 供應鏈 OR 外資評等"
        └── weekly: "{公司} 營收 法說會 財報"

  └── Jina Reader 並行爬取（4 worker，含 1 次重試）
        └── 相關性過濾：文章前 2000 字至少含 2 個財經關鍵字才納入
            過濾詞：股票代碼、公司名、營收、財報、EPS、外資...
```

每支股票組合成完整 context，依序為：
1. 大盤概況（漲跌家數）
2. 股價行情（開高低收/漲跌幅）
3. 技術面指標（MA/RSI/量比/區間位置）
4. 估值指標（PE/PBR/殖利率）
5. 月營收（金額/MoM/YoY）
6. 籌碼面（當日法人 + 5日累計 + 融資融券）
7. 新聞內文

### Phase 3：AI 報告生成（~3 分鐘）

逐支股票送 Ollama 本地模型（qwen2.5:14b），無速率限制。

**Daily 模式（7 大面向）**：
1. 大盤與個股表現
2. 技術面判讀
3. 估值水準
4. 營收趨勢
5. 籌碼解讀
6. 風險/機會預警
7. 操作建議

**Weekly 模式（6 大面向）**：
1. 股價與技術面
2. 估值分析
3. 營收分析
4. 長期展望
5. 籌碼面分析
6. 投資亮點與風險

輸出為 Markdown，含 Obsidian 標籤。

### Phase 4：收尾

1. **signal_history.csv**：寫入 21 筆，23 欄位（股價/技術/估值/營收/籌碼）
2. **每日快報摘要**：漲跌幅前三、法人 5 日買賣超前三、營收月增率前三
3. **LINE Notify**：若有設定 Token，自動推送快報

---

## 產出檔案說明

### Markdown 報告

路徑：`Daily_Reports/{日期}_{代碼}_{mode}.md`

範例：`Daily_Reports/2026-04-14_2330_daily.md`

```markdown
# 2330 台積電 每日動態雷達 (2026-04-14)

**標籤**： #s2330 #台積電 #daily

---

（AI 生成的分析報告）
```

### signal_history.csv

每次執行追加 21 筆（不覆蓋），長期累積可做回測。

---

## CSV 欄位定義

| 欄位 | 說明 | 範例 |
|------|------|------|
| `date` | 報告日期 | 2026-04-14 |
| `code` | 股票代碼 | 2330 |
| `name` | 股票名稱 | 台積電 |
| `close` | 收盤價 | 2055.0 |
| `change_pct` | 漲跌幅(%) | 3.27 |
| `volume` | 成交量(股) | 46188401 |
| `pe` | 本益比 | 31.02 |
| `pbr` | 股價淨值比 | 9.83 |
| `yield_pct` | 殖利率(%) | 1.07 |
| `ma5` | 5日均線 | 1990.0 |
| `ma20` | 20日均線 | 1872.25 |
| `ma60` | 60日均線 | （資料不足時為空） |
| `rsi14` | RSI(14) | 73.33 |
| `volume_ratio` | 量比(vs 5日均量) | 1.28 |
| `bias_20` | 乖離率(vs MA20)(%) | 9.76 |
| `revenue` | 最新月營收(元) | 415191699000 |
| `revenue_mom` | 月增率(%) | 30.7 |
| `revenue_yoy` | 年增率(%) | 45.19 |
| `inst_today` | 三大法人當日(股) | 20223280 |
| `inst_5d` | 三大法人5日累計(股) | 43214241 |
| `foreign_5d` | 外資5日累計(股) | 44954590 |
| `trust_5d` | 投信5日累計(股) | -4035625 |
| `margin_bal` | 融資餘額(張) | 28141 |

---

## Obsidian 整合

### 前置條件

1. 將 `D:\Stock_RAG_Project` 設為 Obsidian Vault（或將 `Daily_Reports` 資料夾加入現有 Vault）
2. 安裝 Dataview 社群插件

### 儀表板

開啟 `Daily_Reports/Dashboard.md`，已內建三個 Dataview 查詢：

- **最新每日雷達**：依日期排序的 daily 報告
- **最新週報**：依日期排序的 weekly 報告
- **依個股查詢**：修改標籤代碼（如 `#s2330` → `#s2454`）即可切換

### 標籤系統

每份報告自動包含標籤，可在 Obsidian 中搜尋或篩選：

| 標籤 | 用途 | 範例 |
|------|------|------|
| `#s{代碼}` | 個股篩選 | `#s2330` |
| `#{名稱}` | 公司名搜尋 | `#台積電` |
| `#{mode}` | 報告類型 | `#daily` / `#weekly` |

---

## LINE Notify 設定

### 1. 取得 Token

1. 前往 https://notify-bot.line.me/my/
2. 登入 LINE 帳號
3. 點「發行權杖」
4. 選擇要接收通知的聊天室
5. 複製 Token

### 2. 填入設定

編輯 `auto_report.py`，找到：

```python
LINE_NOTIFY_TOKEN = ""
```

改為：

```python
LINE_NOTIFY_TOKEN = "你的Token"
```

### 3. 推送內容範例

```
=== 2026-04-14 快報 ===

[漲幅前三]
  台玻(1802) 68 +7.57%
  聯發科(2454) 1720 +6.17%
  智邦(2345) 1890 +3.85%
[跌幅前三]
  兆赫(2485) 78 -3.30%
  華通(2313) 258 -9.11%
  啟碁(6285) 224 -12.00%

[法人5日買超]
  元大台灣50(0050) +348,686,581
  台玻(1802) +82,286,487
  緯創(3231) +62,499,776

[營收月增率前三]
  辛耘(3483) MoM +81.5%
  英業達(2356) MoM +71.9%
  台玻(1802) MoM +69.8%
```

---

## 自動排程設定

### Windows 工作排程器

1. 開啟「工作排程器」（搜尋 Task Scheduler）
2. 建立基本工作
3. 設定：
   - **觸發程序**：每天，時間設 18:45（盤後資料約 18:30 公布）
   - **動作**：啟動程式
   - **程式**：`D:\Stock_RAG_Project\run_stock_report.bat`
   - **起始位置**：`D:\Stock_RAG_Project`
4. 條件：勾選「僅在 AC 電源時執行」（選擇性）

> `run_stock_report.bat` 會自動檢查並啟動 Ollama，不需手動開。
> 週末程式會自動跳過，不產出報告。

---

## 自訂與擴充

### 調整並行數量

```python
NEWS_WORKERS = 3   # 新聞搜尋並行數（太高可能被 DuckDuckGo 限流）
JINA_WORKERS = 4   # 文章爬取並行數（太高可能被 Jina 限流）
```

### 調整 AI 行為

```python
"options": {"temperature": 0.3}   # 0.1=更保守 0.5=更有創意
```

### 新聞過濾關鍵字

在 `get_news_content()` 中的 `rel_kw` 列表可自訂：

```python
rel_kw = [sc, sn, '營收', '財報', '法說', ...]
```

至少命中 2 個關鍵字的文章才會被納入分析。

### 新增資料源

在 `build_market_cache()` 中新增抓取函式，並在 `_fetch_stock_data()` 中加入對應的 `format_xxx()` 即可。

---

## 疑難排解

| 問題 | 原因 | 解法 |
|------|------|------|
| Ollama 連線失敗 | Ollama 未啟動 | 用 `run_stock_report.bat` 執行，或手動 `ollama serve` |
| TWSE 資料全空 | 尚未到盤後時間 / 假日 | 系統會自動 fallback 前一交易日 |
| 上櫃股無技術指標 | TWSE STOCK_DAY 不含上櫃 | 已自動用 FinMind fallback |
| 新聞全部 0 篇 | DuckDuckGo 搜不到 / Jina 爬取失敗 / 過濾太嚴 | 結構化資料仍齊全，報告仍可產出 |
| 報告出現簡體中文 | 模型偶發 | Prompt 已加「請全程使用繁體中文」 |
| 編碼錯誤 (cp950) | Windows 終端不支援 emoji | 用 `PYTHONIOENCODING=utf-8 python auto_report.py` |
| 32b 模型太慢 | 16GB VRAM 不夠，部分 offload 到 CPU | 改回 `qwen2.5:14b` |
| CSV 亂碼 | Excel 預設編碼 | CSV 使用 `utf-8-sig`，Excel 可直接開啟 |

---

## 檔案結構

```
D:\Stock_RAG_Project\
│
├── auto_report.py              # 主程式（所有邏輯）
├── run_stock_report.bat        # 啟動腳本（含 Ollama 自動啟動）
├── signal_history.csv          # 每日信號紀錄（累積）
├── README.md                   # 本文件
│
├── Daily_Reports\              # 報告輸出目錄
│   ├── Dashboard.md            # Obsidian Dataview 儀表板
│   ├── 2026-04-14_2330_daily.md
│   ├── 2026-04-14_2454_daily.md
│   ├── 2026-04-13_2330_weekly.md
│   └── ...
│
├── analyzer.py                 # （舊版）Gemini 分析器
├── crawler.py                  # （舊版）單股爬蟲
├── auto_report - 複製.py       # （舊版備份）
├── 2330_data.txt               # （舊版）台積電爬蟲資料
└── groq.txt                    # （舊版）Groq 筆記
```

> `analyzer.py`、`crawler.py`、`auto_report - 複製.py`、`2330_data.txt`、`groq.txt` 為開發過程中的舊版檔案，目前不使用。

# 碳盤查數據管線與可追溯報告工作台（Carbon Inventory Pipeline）

從原始活動數據 CSV 出發，透過 **Python 標準庫 × SQLite／SQL** 完成格式標準化、五道資料品質檢核、人工覆核留痕、排放係數版本控管與 `Decimal` 精確計算，最終產出三方獨立對帳報表，並一鍵接入 **Streamlit 互動式底稿與盤查報告書**（支援繁體中文／English 雙語點選回溯與 PDF 輸出）。

- 簡報投影片：[`slides/carbon_inventory_pipeline.pptx`](slides/carbon_inventory_pipeline.pptx)
- 線上檢視範例輸出報表：[`examples/sample_reports/`](examples/sample_reports/)（含 [`run_summary.md`](examples/sample_reports/run_summary.md)、[`detection_report.md`](examples/sample_reports/detection_report.md)、[`inventory_summary.md`](examples/sample_reports/inventory_summary.md)）

---

## 系統架構

```mermaid
flowchart LR
    RAW["原始活動量 CSV\ndata/sim_raw/"] --> ING["1. Ingest\n原樣保存 activity_raw"]
    ING --> NORM["2. Normalize\n據點別名 / 5種日期 / MWh→kWh"]
    NORM --> VAL["3. Validate\nR-DUP / R-MISSING / R-NEG / R-MAG / R-MONTH"]
    VAL --> REV["4. Review\n人工覆核與理由留痕（不改原始檔）"]
    CFG["官方係數與多版本設定\nconfig/*.csv"] --> CALC["5. Calculate\nPython Decimal 逐筆逐氣體計算"]
    REV --> CALC
    CALC --> EXP["6. Export & 對帳\nSQL vs Decimal vs Excel 公式"]
    EXP --> APP["7. Streamlit 工作台\n底稿與報告書雙向點選追溯 + PDF"]
```

---

## 核心驗證成果（預設模擬資料集）

| 指標項目 | 實測結果 | 說明 |
|---|---|---|
| **原始輸入處理** | `117` 筆 → 入帳 `60` 筆／排除 `57` 筆 | `9` 筆品質異常排除；`48` 筆因燃料熱值／航空係數待補誠實標記 `factor_missing`（狀態 `incomplete`） |
| **注入錯誤偵測率** | **31 / 31（100%）**，False Positive **0** | 涵蓋重複列、空白、負數、離群值、數量級可疑、缺月、日期格式與據點別名（檢核邏輯與答案表完全隔離） |
| **排放量計算結果** | 總計 **980.328630 tCO₂e** | Scope 1：`25.197850`｜Scope 2：`954.753941`｜Scope 3：`0.376839` tCO₂e |
| **三方獨立對帳** | **全數 PASS**（誤差 `< 1e-6 kg`） | SQL `SUM` vs Python `Decimal` 精確加總 vs Excel 原生公式 `=D*E` 與 `SUMIF` 獨立重算 |
| **自動化測試套件** | **75 passed** | 涵蓋單元測試、A2～A10 驗收測試、人工覆核、係數版本比較與對抗式邊界測試 |

---

## 快速開始（Windows PowerShell）

### 1. 建立虛擬環境並安裝套件

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. 執行管線、測試與工作台

在專案根目錄執行下列指令。工作台會持續占用終端機，所以請最後啟動。

```powershell
.\.venv\Scripts\python.exe -m pipeline.run --raw data/sim_raw/activity_raw.csv --db reports/pipeline.db --out reports/
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m streamlit run app/streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

管線產物會寫入 `reports/`。工作台啟動後，開啟 [Streamlit 工作台](http://127.0.0.1:8501)。

### 3. 進階 CLI 指令（人工覆核與係數版本影響比較）

```powershell
# 套用人工覆核決策示範檔與指定電力係數版本執行管線
.\.venv\Scripts\python.exe -m pipeline.run `
  --raw data/sim_raw/activity_raw.csv `
  --db reports/pipeline.db `
  --out reports/ `
  --review config/review_decisions.example.csv

# 比較同一排放係數在不同版本下的各 Scope 排放差異（固定以舊版為比較基準）
.\.venv\Scripts\python.exe -m pipeline.compare_factors `
  --raw data/sim_raw/activity_raw.csv `
  --config-dir config/ `
  --factor EF-GSL-MOB `
  --old 113年2月5日公告 `
  --new 113年2月5日公告 `
  --out reports/
```

---

## 專案目錄導覽

| 目錄／檔案 | 說明 |
|---|---|
| [`app/`](app/) | Streamlit 互動底稿與盤查報告工作台（含 `pipeline_bridge.py` 串接管線標準底稿、雙語切換與 PDF 匯出） |
| [`pipeline/`](pipeline/) | 核心資料管線套件（本體僅依賴 Python 標準庫 `sqlite3`、`decimal`、`csv`、`hashlib`） |
| [`sql/`](sql/) | SQLite 14 張資料表 Schema、4 個彙總 Views 與 8 支獨立檢核／報表 SQL 查詢 |
| [`config/`](config/) | 官方排放係數表、IPCC AR5 GWP、排放源設定與人工覆核決策設定檔 |
| [`data/`](data/) | 固定種子模擬原始活動資料（`sim_raw/`）、示範底稿與參考報告書 PDF |
| [`examples/sample_reports/`](examples/sample_reports/) | 管線實際產出之報表與 `reconciliation_workbook.xlsx` 獨立對帳檔範例 |
| [`slides/`](slides/) | 專案簡報投影片（可由 `scripts/update_slides.py` 依最新報表自動更新數據） |
| [`docs/`](docs/) | 技術文件：[系統架構](docs/ARCHITECTURE.md)、[設計決策與假設](docs/DECISIONS.md)、[手算驗證範例](docs/CALC_EXAMPLES.md) |
| [`tests/`](tests/) | 75 項單元測試、端到端驗收測試與邊界測試 |

---

## 資料來源、授權與聲明

1. **模擬活動數據**：本專案所有企業名稱與活動數據均由固定隨機種子程式（`data/sim_raw/generate_raw_data.py`）產生，不涉及任何真實企業或個人資料。
2. **排放係數與缺值揭露原則**：係數結構整理自環境部氣候變遷署公告溫室氣體排放係數與經濟部能源署電力排碳係數，逐筆標註 `verified`、`assumption` 或 `pending`。尚未查核之燃料低位熱值與航空係數一律留空標記 `pending`，絕不自行編造數值。
3. **參考報告書範本**：互動報告章節編排參考經濟部《114 年溫室氣體盤查報告書》（依[政府資料開放授權條款第 1 版](https://data.gov.tw/license)提供，存放於 `data/reference/` 且未修改原檔內容）。
4. **AI 協作聲明**：本專案由 AI 協作建立程式骨架、SQL 查詢與自動化測試；領域規則定義（盤查邊界、檢核門檻、人工覆核防呆、係數取捨原則）以及最終數據與獨立對帳結果均經人工審核與驗證。

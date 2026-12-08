# Changelog

本檔案記錄碳盤查資料管線與互動報告工作台之版本變更紀錄。

## [v0.1.0] - 2026-12-05

### 新增功能
- **原樣載入與可追溯資料庫架構（`pipeline/ingest.py` + `sql/`）**：建立 14 張 SQLite 資料表與 4 個彙總 Views，將原始活動量 CSV 原樣保存於 `activity_raw`（全 `TEXT`、永不修改），並記錄輸入檔 `SHA-256`。
- **格式標準化（`pipeline/normalize.py`）**：支援據點別名正規化（`N-SITE`）、五種西元／民國日期格式解析（`N-DATE`）與外購電力 `MWh → kWh` 自動換算（`N-UNIT`），所有自動處理均寫入 `validation_log`。
- **資料品質檢核規則（`pipeline/validate.py`）**：實作 SQL 視窗函數重複偵測（`R-DUP`）、空白檢核（`R-MISSING`）、負值檢核（`R-NEG`）、序列中位數數量級異常檢核（`R-MAG`）與 SQL 遞迴 CTE 缺月偵測（`R-MONTH`）。
- **人工覆核決策與修正理由留痕（`pipeline/review.py`）**：支援 `--review` 載入 `accept_exclusion`、`correct`（含外購電力 `MWh` 換算）與 `reinstate` 三種覆核決策；嚴格檢查可修正錯誤集合，完整記錄套用與拒絕原因至 `review_decision` 表與 `review_decisions.csv`，永不覆蓋 `activity_raw`。
- **排放係數多版本管理與影響分析（`pipeline/factors.py`、`pipeline/compare_factors.py`）**：`emission_factors` 採 `(factor_id, gas, version)` 主鍵與 `is_active` 預設選用機制，支援 `--factor-version` 單次覆寫與 `factor_snapshot.csv` 快照輸出；提供新舊版本差異比較工具（固定以舊版為分母，單位不同自動標示「不可直接比較」）。
- **精確計算與三方獨立對帳（`pipeline/calculate.py`、`pipeline/export.py`、`pipeline/excel_recon.py`）**：以 Python `Decimal` 逐筆逐氣體計算 Scope 1／2／3 排放量；缺係數或熱值時誠實標記 `factor_missing` 並將執行狀態設為 `incomplete`；自動產出 SQL vs Python `Decimal` 對帳表與原生公式 Excel 對帳活頁簿（`reconciliation_workbook.xlsx`）。
- **Streamlit 互動底稿與報告工作台串接（`app/`）**：提供雙語（繁體中文／English）底稿與報告雙向點選追溯、Excel 匯入驗證、報告編輯覆核與 PDF 輸出，並整合「資料管線 → 底稿」分頁一鍵執行管線並載入標準底稿。

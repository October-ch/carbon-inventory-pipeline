# 系統架構（ARCHITECTURE）

本文件說明碳盤查資料管線與互動報告工作台的目錄結構、資料流、資料庫 Schema 與 SQL 角色。

## 1. 目錄結構

```text
carbon-inventory-pipeline/
├── app/                             # Streamlit 互動底稿與報告工作台（中英雙語）
│   ├── streamlit_app.py             # Streamlit 應用程式主入口
│   ├── pipeline_bridge.py           # 串接資料管線與底稿系統（不依賴 streamlit）
│   ├── inventory.py                 # 底稿驗證、Decimal 重算與報告指標對應
│   ├── workflow_ui.py               # Excel 匯入、報告覆核與 PDF 預覽流程
│   ├── excel_io.py                  # 範例底稿匯出與 SHA-256 驗證匯入
│   ├── report_export.py             # 報告快照凍結與 PDF 產出
│   ├── pdf_preview.py               # 內嵌連續捲動 PDF 預覽器
│   ├── localization.py              # 繁體中文 / English 介面與報告對照
│   └── components/audit_workspace/  # 左右連動工作台前端元件
├── pipeline/                        # 核心資料管線（本體僅用 Python 標準庫）
│   ├── config.py                    # 路徑、物理常數、CSV 與 Decimal 工具
│   ├── db.py                        # SQLite 連線、執行 sql/*.sql、寫入檢核紀錄
│   ├── ingest.py                    # 原樣載入 activity_raw 與據點別名主檔
│   ├── normalize.py                 # 據點別名、五種日期格式、外購電力 MWh→kWh 換算
│   ├── validate.py                  # 五道資料品質檢核規則（R-DUP～R-MONTH）
│   ├── review.py                    # 人工覆核決策驗證與套用（H-REVIEW）
│   ├── factors.py                   # 係數載入、多版本選用（factor_selection）與快照
│   ├── calculate.py                 # Python Decimal 逐筆逐氣體排放計算
│   ├── excel_recon.py               # Excel 原生公式獨立對帳活頁簿輸出
│   ├── compare_factors.py           # 排放係數新舊版本影響比較工具
│   ├── evaluate.py                  # 獨立比對錯誤答案表計算偵測率
│   ├── export.py                    # 輸出摘要、對帳、標準底稿、覆核與執行摘要
│   └── run.py                       # CLI 主入口
├── sql/
│   ├── schema.sql                   # 14 張資料表（含 PK / FK / CHECK / 索引）
│   ├── views.sql                    # 4 個彙總與稽核 Views
│   └── queries/                     # 8 支獨立具名 SQL 查詢檔
├── config/                          # 排放係數、GWP、熱值、排放源與人工覆核設定（CSV）
├── data/                            # 模擬原始活動量（sim_raw/）、底稿與參考報告書範本
├── examples/sample_reports/         # 預先產出之完整報表與 Excel 對帳範例（可直接線上檢視）
├── slides/                          # 專案簡報（carbon_inventory_pipeline.pptx）
├── scripts/update_slides.py         # 由實際報表與測試數量自動同步更新簡報數據
├── docs/                            # 架構說明、設計決策與手算驗證範例
└── tests/                           # 75 項單元、整合與對抗式邊界測試
```

## 2. 資料流圖

```mermaid
flowchart TD
    RAW["activity_raw.csv + sites.csv"] --> S1["1. ingest.py\n原樣寫入 activity_raw（永不修改）"]
    CFG["config/*.csv\n+ --factor-version"] --> S2["2. factors.py\n載入 emission_factors 並選用版本至 factor_selection"]
    S1 --> S3["3. normalize.py\n據點別名 / 五種日期 / 外購電力 MWh→kWh\n寫入 activity_clean + validation_log"]
    S3 --> S4["4. validate.py\nR-DUP → R-MISSING → R-NEG → R-MAG → R-MONTH"]
    REVCSV["review_decisions.csv\n(--review)"] --> S5["5. review.py\n套用 accept_exclusion / correct / reinstate\n寫入 review_decision + H-REVIEW log（不重跑 R-MAG）"]
    S4 --> S5
    S2 --> S6["6. calculate.py\n僅讀 factor_selection 選中版本\n以 Decimal 逐筆逐氣體計算 inventory_result"]
    S5 --> S6
    S6 --> S7["7. run_metadata + run_factor_snapshot\n凍結本次執行中繼資料與係數快照"]
    S7 --> S8["8. evaluate.py（選用）\n比對 injected_errors_key.csv（忽略 H-REVIEW）"]
    S7 --> S9["9. export.py + excel_recon.py\nCSV / Markdown 報表 + reconciliation_workbook.xlsx"]
    S9 --> S10["10. app/pipeline_bridge.py\n轉換 standard_worksheet.csv 載入 Streamlit 互動報告"]
```

## 3. 資料庫 14 張資料表一覽

| 分類 | 名稱 | 主鍵 / 關鍵約束 | 用途 |
|---|---|---|---|
| 主檔 | `sites`、`site_alias` | `site_code` / `alias` | 據點標準名稱與別名對照 |
| 活動量 | `activity_raw` | `record_id`（全 TEXT） | 原始輸入原樣保存，永不修改 |
| 活動量 | `activity_clean` | `record_id`、`CHECK(status IN ('ok','excluded'))` | 標準化與覆核後之可計算活動量 |
| 稽核與覆核 | `validation_log` | `log_id`、`action` 含 `'manual_fixed'`、`review_status` | 自動修正、異常排除與人工覆核軌跡 |
| 稽核與覆核 | `review_decision` | `decision_id`、`CHECK(applied IN (0,1))` | 人工覆核決策明細（含被拒絕紀錄與理由） |
| 係數與版本 | `emission_sources` | `source_id`、`UNIQUE(site_code,category,item)` | 據點 × 項目對應 Scope 與 `factor_id` |
| 係數與版本 | `emission_factors` | `(factor_id, gas, version)`、`is_active IN (0,1)` | 排放係數多版本主檔（保留舊版不覆蓋） |
| 係數與版本 | `factor_selection` | `(factor_id, gas)` FK → `emission_factors` | 本次執行選用之唯一係數版本 |
| 係數與版本 | `heating_values`、`gwp` | `(fuel, year)` / `gas` | 燃料低位熱值與 IPCC AR5 GWP |
| 結果與快照 | `inventory_result` | `result_id` | 逐筆、逐氣體排放量與採用之 `factor_version` |
| 結果與快照 | `run_metadata` | `run_id` | 執行狀態、輸入 SHA-256 與筆數統計 |
| 結果與快照 | `run_factor_snapshot` | `(run_id, factor_id, gas)` | 凍結該次執行實際採用之係數值與來源 |

# 設計決策與假設紀錄（DECISIONS）

本文件記錄碳盤查資料管線在規格、係數、人工覆核、版本管理與獨立對帳上的所有假設與架構取捨。

## 1. 排放源假設（`config/emission_sources.csv`）

因模擬原始資料未標註固定／移動源與發生頻率，本專案採以下假設（使用者可直接編輯 `config/emission_sources.csv` 調整）：

| 項目 | 據點 | Scope | 類型（`source_type`） | 對應係數 | 預期頻率 | 假設理由 |
|---|---|---:|---|---|---|---|
| 外購電力 | 全部 4 據點（TPE/TYN/TXG/KHH） | 2 | `purchased_electricity` | `EF-ELE-114` | `monthly` | 每月皆有台電電費單 |
| 柴油 | 桃園廠（TYN） | 1 | `stationary` | `EF-DSL-STAT` | `monthly` | 假設為廠區固定設備（發電機／鍋爐） |
| 柴油 | 台中倉儲（TXG） | 1 | `mobile` | `EF-DSL-MOB` | `monthly` | 假設為倉儲移動設備（堆高機／貨車） |
| 汽油 | 台北總部（TPE）、高雄辦公室（KHH） | 1 | `mobile` | `EF-GSL-MOB` | `monthly` | 假設為公務車移動燃燒 |
| R-410A | 全部 4 據點（有補充紀錄者） | 1 | `fugitive` | `EF-R410A` | `event` | 冷媒補充屬不定期維修事件；以補充量視為逸散量（質量平衡法） |
| 高鐵 | 台北總部（TPE） | 3 | `business_travel` | `EF-HSR` | `monthly` | 模擬總部每月固定有商務高鐵差旅 |
| 飛機 | 台北總部（TPE） | 3 | `business_travel` | `EF-AIR` | `event` | 航空差旅屬不定期事件 |

## 2. 係數、熱值與 GWP 取捨

| 項目 | 取值 | 狀態（`status`） | 依據與說明 |
|---|---|---|---|
| 燃燒係數（固定源／移動柴油） | 見 `config/emission_factors.csv` | `verified` | 環境部 113/2/5 環部授氣字第 1139101231 號附表一（單位 kg/TJ，基於低位熱值） |
| 車用汽油移動源 CH4 / N2O | 3.8 / 5.7 kg/TJ | `assumption` | 預設採「1995 年後低里程輕型車輛」；備選（未控制 33/3.2、氧化觸媒 25/8.0）亦保留於係數表，待使用者依車隊現況確認 |
| 品項名稱對應 | `汽油` → `車用汽油` | `verified` | 定義於 `config/item_fuel_map.csv`，對齊環境部公告燃料名稱 |
| 燃料燃燒 CH4 之 GWP | 30（`CH4_fossil`） | `assumption` | 依附表四（IPCC AR5）註 1「石化甲烷適用於化石燃料排放之甲烷」；一般 CH4=28 保留於 `config/gwp.csv` |
| 冷媒 R-410A 之 GWP | 1,923.5 kgCO2e/kg | `assumption` | 公告未直接列出 R-410A，假設 HFC-32（677）與 HFC-125（3,170）各占 50% 質量推導：`0.5×677 + 0.5×3170`；`factor_basis=推導` |
| 外購電力係數 | 0.466 kgCO2e/kWh | `pending` | 經濟部能源署 114 年度產業電力排碳係數；使用者尚未核對官方公告（另有公用售電業整體 0.467），目前可計算但在 `run_summary.md` 列為未核實 |
| 高鐵係數 | 0.034 kgCO2e/pkm | `assumption` | 環境部產品碳足跡資訊網（2018 年公告）；原始資料庫未標示單位且屬「產品碳足跡」，假設為 kgCO2e/pkm |
| 飛機係數 | 空白 | `pending` | 嚴禁杜撰數字；計算階段記 `factor_missing` 並排除，使執行狀態為 `incomplete` |
| 燃料低位熱值（2025） | 空白（車用汽油、柴油） | `pending` | 待使用者填入 114 年度低位熱值官方公告值；單元／整合測試僅透過 `tests/fixtures/heating_values_TEST_ONLY.csv` 驗證公式 |

## 3. 檢核與計算細節決策

1. **`R-DUP` 去重鍵**：以 `(site_code, period_month, category, item, quantity_std)` 判定完全相同，保留最小 `record_id`。
2. **`R-MAG` 不自動換算**：`unit_magnitude_suspect`（`< m/100`）只標記並排除，不自動乘以 1000，避免將真實低用量或停工月誤改。
3. **`R-MONTH` 不重複報錯**：若該月在原始資料中有紀錄但被其他規則排除，不重複記錄 `missing_month`。
4. **缺係數不計入資料品質 false positive**：`factor_missing`、`source_unmapped`、`unit_mismatch` 屬設定完整性問題，不計入 `detection_report` 的 FP。
5. **標準底稿欄位對齊原型**：`standard_worksheet.csv` 欄位順序完全對齊 `data/模擬盤查底稿.csv`，可直接透過 `pipeline_bridge.py` 載入 Streamlit 報告與追溯介面。
6. **冪等性與時間戳**：CSV 與 Markdown 報表不含執行時間戳；Excel 對帳活頁簿固定 `properties.created` 與 `properties.modified` 為 `2025-01-01T00:00:00`，確保重跑結果一致。

## 4. 人工覆核機制（`pipeline/review.py`）與「不重跑 R-MAG」決策

1. **原始資料絕對不可變（I2）**：人工覆核僅更新 `activity_clean` 與 `validation_log.review_status`，並新增 `review_decision` 與 `H-REVIEW` 稽核紀錄，`activity_raw` 永遠保留原始字串。
2. **依錯誤性質限制決策範圍**：
   - `correct`（修正數值／單位）：僅允許該筆所有 error 屬於 `{missing_value, negative_value, quantity_unparseable, unit_magnitude_suspect, outlier}`；若外購電力修正單位為 `MWh`，自動沿用 `normalize.convert_unit` 乘以 1000 轉為 `kWh`。
   - `reinstate`（確認原值無誤恢復入帳）：僅允許 `{outlier, unit_magnitude_suspect}`（例如歲修停工導致極低用電、或專案長途用油屬實）。空白或負數在物理上不可直接作為有效活動量恢復。
   - `accept_exclusion`（確認排除）：適用任何錯誤類型。其中 `duplicate`、`site_unmatched`、`date_unparseable` 因涉及主鍵重複或主檔／期間無法歸屬，**僅允許 `accept_exclusion`**，若嘗試 `correct` 或 `reinstate` 會寫入 `review_rejected`（`applied=0`）並拒絕變更。
3. **修正／恢復後不再重跑 `R-MAG`**：
   - **理由一（尊重人工實質查核）**：若一筆真實停工月低用電（如 `R0027`）經人工核對電費單後以 `reinstate` 恢復入帳，重跑 `R-MAG` 會立即因 `< m/100` 將其再次排除，使 `reinstate` 失效。
   - **理由二（中位數基準穩定與可預期性）**：避免人工修正一筆資料後改變同序列中位數，連鎖觸發其他原本通過的邊界資料被排除，確保覆核決策效果單純且可稽核。
4. **與偵測率評估隔離**：`evaluate.py` 以原始檢核規則紀錄判定偵測率，且排除 `rule_id='H-REVIEW'` 之紀錄，避免人工覆核紀錄干擾檢核規則本身的 FP 統計。

## 5. 係數版本管理與不可直接比較規則（`pipeline/factors.py`、`pipeline/compare_factors.py`）

1. **保留歷史版本不覆蓋**：`emission_factors` 主鍵擴充為 `(factor_id, gas, version)`。預設每個 `(factor_id, gas)` 必須有且僅有一列 `is_active=1`（0 列或多於 1 列皆立即拋出 `ValueError`，防止靜默選錯係數）。
2. **單次覆寫與快照凍結**：透過 `--factor-version FACTOR_ID=VERSION` 或 `factor_overrides` 可在單次執行選用指定版本寫入 `factor_selection` 與 `run_factor_snapshot`（匯出 `factor_snapshot.csv`），資料庫中其餘版本列保持原樣。
3. **版本影響比較之分母與不可比規則**：
   - 比較報表（`factor_impact_<fid>_<old>_vs_<new>.csv/.md`）將子執行隔離於 `_compare/old|new/`，**絕不覆寫主報表**。
   - 百分比變動固定以舊版為分母：`pct_diff = (new - old) / old`（於報表表頭與明細明確標示分母為 `old`）；當 `old = 0` 時標示「不可計算」。
   - 若任一氣體在新舊版本間的 `ef_unit` 或 `activity_unit` 不同（例如 `kgCO2e/pkm` 對 `kgCO2e/trip`），代表量化基準不同，系統判定 `comparable = False`，強制標示 **「不可直接比較」** 且不計算百分比，避免產生誤導性的增減幅度。
   - 報表固定附註：「數值差異不代表哪個版本較正確；不會改寫既有盤查結果」。

## 6. Excel 獨立對帳的獨立性與限制（`pipeline/excel_recon.py`）

1. **獨立重算設計**：「明細」工作表針對單一 CO2e 係數列（外購電力、冷媒、高鐵等）在 `excel_co2e_kg` 欄寫入原生 Excel 公式 `=D{r}*E{r}`（活動量 × 排放係數），「對帳」工作表再以 `SUMIF` 公式從「明細」彙總各 Scope 與總計，並以公式 `=IF(ABS(D{r})<0.000001,"PASS","FAIL")` 與管線 `Decimal` 合計比對，完全不引用管線算出的單筆排放量欄。
2. **多氣體燃料列的結構限制**：固定源與移動源燃料燃燒在環境部方法學下須先以「公升 × 低位熱值 NCV × `4.1868e-9`」換算為熱量（TJ），再分別乘上 `CO2`、`CH4`、`N2O` 三種氣體係數與各自 GWP 加總。因標準底稿每筆僅呈現單一有效係數欄（四捨五入或正規化比值），無法在不引入額外熱值與 GWP 附表的情況下僅靠底稿單一乘式無損重算；故對此類資料明確標記 `可獨立重算 = "N"`、填入管線精確值，並在 `run_summary.md` 同步揭露筆數，兼顧透明度與稽核誠實性。

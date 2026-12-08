# 執行摘要（run_summary）

> [!WARNING]
> 本次執行狀態為 **incomplete**：部分資料因缺係數或熱值未計算，總量不完整。

## 執行資訊

| 欄位 | 值 |
|---|---|
| run_id | run-64d1e9f13a7c |
| git_commit | unknown |
| input_sha256 | 64d1e9f13a7c911553d27f5648933f68b72dad19839b275b87d0ea628c923047 |
| status | incomplete |
| n_rows_raw | 117 |
| n_ok | 60 |
| n_excluded | 57 |
| n_missing_factor | 48 |

（執行時間 started_at 只記錄在資料庫 run_metadata，報表不含時間戳以確保冪等。）

## 排放量（依 scope）

| scope | 筆數 | tCO2e |
|---|---:|---:|
| 1 | 5 | 25.197850 |
| 2 | 45 | 954.753941 |
| 3 | 10 | 0.376839 |

SQL 與 Python Decimal 對帳：全部 PASS
Excel 獨立對帳（reconciliation_workbook.xlsx）：單一係數可獨立重算 60 筆、多氣體燃料列無法以單一乘式重算 0 筆。

## 人工覆核

- 套用筆數：0（accept_exclusion: 0、correct: 0、reinstate: 0）
- 拒絕筆數：0
- 明細見 review_decisions.csv（原始 activity_raw 永不修改）

## 被排除筆數（依原因）

| 原因 | 筆數 | record_id |
|---|---:|---|
| factor_missing | 48 | R0049 R0050 R0051 R0052 R0053 R0054 R0055 R0056 R0057 R0058 R0059 R0060 R0063 R0064 R0065 R0066 R0067 R0068 R0069 R0070 R0071 R0072 R0073 R0074 R0075 R0077 R0078 R0079 R0080 R0081 R0082 R0083 R0084 R0085 R0086 R0087 R0088 R0089 R0090 R0091 R0092 R0093 R0094 R0095 R0103 R0107 R0111 R0113 |
| duplicate | 3 | R0115 R0116 R0117 |
| outlier | 2 | R0061 R0076 |
| unit_magnitude_suspect | 2 | R0013 R0027 |
| missing_value | 1 | R0062 |
| negative_value | 1 | R0001 |

## 缺月（R-MONTH）

- KHH 2025-03 燃料/汽油：原始資料無此月紀錄（S08）
- TPE 2025-02 差旅/高鐵：原始資料無此月紀錄（S13）
- TPE 2025-11 差旅/高鐵：原始資料無此月紀錄（S13）

## 本次使用的係數版本

| factor_id | gas | 版本 | 值 | 單位 | 狀態 |
|---|---|---|---|---|---|
| EF-AIR | CO2e | （未標示） | （空白） | kgCO2e/pkm | pending |
| EF-DSL-MOB | CH4 | 113年2月5日公告 | 3.9 | kg/TJ | verified |
| EF-DSL-MOB | CO2 | 113年2月5日公告 | 74100 | kg/TJ | verified |
| EF-DSL-MOB | N2O | 113年2月5日公告 | 3.9 | kg/TJ | verified |
| EF-DSL-STAT | CH4 | 113年2月5日公告 | 3 | kg/TJ | verified |
| EF-DSL-STAT | CO2 | 113年2月5日公告 | 74100 | kg/TJ | verified |
| EF-DSL-STAT | N2O | 113年2月5日公告 | 0.6 | kg/TJ | verified |
| EF-ELE-114 | CO2e | 114年度 | 0.466 | kgCO2e/kWh | pending |
| EF-GSL-MOB | CH4 | 113年2月5日公告 | 3.8 | kg/TJ | assumption |
| EF-GSL-MOB | CO2 | 113年2月5日公告 | 69300 | kg/TJ | verified |
| EF-GSL-MOB | N2O | 113年2月5日公告 | 5.7 | kg/TJ | assumption |
| EF-GSL-MOB-OXC | CH4 | 113年2月5日公告 | 25 | kg/TJ | verified |
| EF-GSL-MOB-OXC | CO2 | 113年2月5日公告 | 69300 | kg/TJ | verified |
| EF-GSL-MOB-OXC | N2O | 113年2月5日公告 | 8.0 | kg/TJ | verified |
| EF-GSL-MOB-UNC | CH4 | 113年2月5日公告 | 33 | kg/TJ | verified |
| EF-GSL-MOB-UNC | CO2 | 113年2月5日公告 | 69300 | kg/TJ | verified |
| EF-GSL-MOB-UNC | N2O | 113年2月5日公告 | 3.2 | kg/TJ | verified |
| EF-GSL-STAT | CH4 | 113年2月5日公告 | 3 | kg/TJ | verified |
| EF-GSL-STAT | CO2 | 113年2月5日公告 | 69300 | kg/TJ | verified |
| EF-GSL-STAT | N2O | 113年2月5日公告 | 0.6 | kg/TJ | verified |
| EF-HSR | CO2e | 2018年公告 | 0.034 | kgCO2e/pkm | assumption |
| EF-R410A | CO2e | 113年2月5日公告 | 1923.5 | kgCO2e/kg | assumption |

## 未核實／假設／pending 清單（每個係數列一次）

| 類型 | 項目 | 值 | 單位 | 狀態 | 說明 |
|---|---|---|---|---|---|
| emission_factor | EF-AIR / CO2e | （空白） | kgCO2e/pkm | pending | 尚無係數：不得使用任何數字，待使用者提供官方來源 |
| emission_factor | EF-ELE-114 / CO2e | 0.466 | kgCO2e/kWh | pending | 使用者尚未到官方公告核對；另有公用售電業整體數字 0.467 |
| emission_factor | EF-GSL-MOB / CH4 | 3.8 | kg/TJ | assumption | 預設採「1995 年後低里程輕型車輛」；實際車輛技術待使用者確認 |
| emission_factor | EF-GSL-MOB / N2O | 5.7 | kg/TJ | assumption | 預設採「1995 年後低里程輕型車輛」；實際車輛技術待使用者確認 |
| emission_factor | EF-HSR / CO2e | 0.034 | kgCO2e/pkm | assumption | 資料庫未標示單位，假設為 kgCO2e/pkm；產品碳足跡係數不等同組織型排放係數 |
| emission_factor | EF-R410A / CO2e | 1923.5 | kgCO2e/kg | assumption | 公告未直接列出 R-410A；假設 HFC-32／HFC-125 各 50% 質量：0.5×677＋0.5×3170；補充量視為逸散量（質量平衡法） |
| gwp | CH4_fossil | 30 |  | assumption | 石化甲烷（註 1：適用於化石燃料排放之甲烷）；燃料燃燒 CH4 採此值屬判斷 |
| heating_value | 柴油 / 2025 | （空白） | kcal/L | pending | 待填：114 年度低位熱值公告值（由使用者查核後填入） |
| heating_value | 車用汽油 / 2025 | （空白） | kcal/L | pending | 待填：114 年度低位熱值公告值（由使用者查核後填入） |

排放源設定（config/emission_sources.csv）全部屬假設，說明見 docs/DECISIONS.md。

## 偵測率摘要

- false positive：0 / 12（0.00%）
- 詳見 detection_report.md

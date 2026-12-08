# 偵測率報告

以注入錯誤答案表比對管線的檢核結果。答案表只在本階段讀取，檢核邏輯不讀取。

| 錯誤類型 | 注入 | 偵測到 | 漏掉 | 偵測率 | 備註 |
|---|---:|---:|---:|---:|---|
| duplicate | 3 | 3 | 0 | 1.0000 |  |
| missing_value | 1 | 1 | 0 | 1.0000 |  |
| negative_value | 1 | 1 | 0 | 1.0000 |  |
| date_format | 8 | 8 | 0 | 1.0000 |  |
| site_name_variant | 8 | 8 | 0 | 1.0000 |  |
| unit_mwh_convertible | 3 | 3 | 0 | 1.0000 |  |
| outlier | 2 | 2 | 0 | 1.0000 |  |
| unit_magnitude_suspect | 2 | 2 | 0 | 1.0000 |  |
| missing_month | 3 | 3 | 0 | 1.0000 |  |
| missing_month（可偵測者） | 3 | 3 | 0 | 1.0000 | 僅計 monthly 排放源；event 型（冷媒、飛機）缺月設計上無法偵測 |
| 合計（含設計上無法偵測） | 31 | 31 | 0 | 1.0000 |  |
| 合計（不含設計上無法偵測） | 31 | 31 | 0 | 1.0000 |  |
| false_positive |  | 0 |  | 0.0000 | FP 率 = FP 數 / 被標為 error 的項目數（12） |

- 偵測率以 0～1 表示（1.0000 = 100%）。
- false_positive 列的「偵測到」欄為 FP 數；偵測率欄為 FP 率。
- 計算階段的 factor_missing／source_unmapped／unit_mismatch 屬設定完整性問題，不計入 FP。

# 排放量計算手算範例（CALC_EXAMPLES）

本文件取自本次實際管線執行結果（`reports/pipeline.db`），示範**外購電力、冷媒、高鐵**各一筆的完整手算步驟，並以符號列出**燃料燃燒**的計算公式（因 114 年度低位熱值尚未填入，此處不放燃料數字範例）。

---

## 範例 1：外購電力（Scope 2，含 MWh → kWh 換算）

- **原始資料（`activity_raw`）**：`record_id = R0012`
  - 據點：`台中倉儲` → 標準化為 `TXG`
  - 期間：`2025-12-01`
  - 項目：`外購電力`，活動量：`21.861 MWh`
- **步驟 1｜單位標準化（`normalize`）**：
  $$\text{活動量}_{\text{std}} = 21.861\text{ MWh} \times 1{,}000 = 21{,}861\text{ kWh}$$
  （`validation_log` 記錄 `info / unit_mwh_convertible / auto_fixed`）
- **步驟 2｜對應排放源與係數**：
  - 排放源：`S03`（`TXG` / 用電 / 外購電力），Scope 2
  - 係數：`EF-ELE-114`（經濟部能源署 114 年度產業電力排碳係數，狀態：`pending`）
  - $\text{EF} = 0.466\text{ kgCO}_2\text{e/kWh}$
- **步驟 3｜排放量計算（Python `Decimal`）**：
  $$\text{CO}_2\text{e} = 21{,}861 \times 0.466 = 10{,}187.226\text{ kgCO}_2\text{e} = 10.187226\text{ tCO}_2\text{e}$$
- **資料庫驗證**：`inventory_result` 中 `result_id = R0012-CO2e` 之 `co2e_kg = 10187.226`。

---

## 範例 2：冷媒逸散（Scope 1，R-410A 推導 GWP）

- **原始資料（`activity_raw`）**：`record_id = R0098`
  - 據點：`桃園廠` → 標準化為 `TYN`
  - 期間：`2025-03-01`
  - 項目：`R-410A`，補充量：`3.2 kg`（依質量平衡法視為逸散量）
- **步驟 1｜R-410A GWP 推導**（環境部附表四 IPCC AR5，假設 HFC-32 與 HFC-125 各占 50% 質量，狀態：`assumption`）：
  $$\text{GWP}_{\text{R-410A}} = 0.5 \times 677 + 0.5 \times 3{,}170 = 338.5 + 1{,}585 = 1{,}923.5\text{ kgCO}_2\text{e/kg}$$
- **步驟 2｜對應排放源與係數**：
  - 排放源：`S10`（`TYN` / 冷媒 / R-410A），Scope 1
  - 係數：`EF-R410A`（版本：`113年2月5日公告`，`factor_basis = 推導`）
- **步驟 3｜排放量計算（Python `Decimal`）**：
  $$\text{CO}_2\text{e} = 3.2 \times 1{,}923.5 = 6{,}155.2\text{ kgCO}_2\text{e} = 6.1552\text{ tCO}_2\text{e}$$
- **資料庫驗證**：`inventory_result` 中 `result_id = R0098-CO2e` 之 `co2e_kg = 6155.2`。

---

## 範例 3：商務差旅——高鐵（Scope 3）

- **原始資料（`activity_raw`）**：`record_id = R0101`
  - 據點：`台北總部` → 標準化為 `TPE`
  - 期間：`2025-01-01`
  - 項目：`高鐵`，延人公里：`1,184.8 pkm`
- **步驟 1｜對應排放源與係數**：
  - 排放源：`S13`（`TPE` / 差旅 / 高鐵），Scope 3
  - 係數：`EF-HSR`（環境部產品碳足跡資訊網 2018 年公告，狀態：`assumption`）
  - $\text{EF} = 0.034\text{ kgCO}_2\text{e/pkm}$
- **步驟 2｜排放量計算（Python `Decimal`）**：
  $$\text{CO}_2\text{e} = 1{,}184.8 \times 0.034 = 40.2832\text{ kgCO}_2\text{e} = 0.0402832\text{ tCO}_2\text{e}$$
- **資料庫驗證**：`inventory_result` 中 `result_id = R0101-CO2e` 之 `co2e_kg = 40.2832`。

---

## 燃料燃燒計算公式（符號表示）

> 因 114 年度低位熱值（$\text{NCV}$）尚未由使用者填入 `config/heating_values.csv`，以下僅以符號呈現公式，不放入數字範例。

設某筆通過檢核的燃料活動量為 $Q$（公升，L），該燃料之低位熱值為 $\text{NCV}$（$\text{kcal/L}$），依環境部公告之低位熱值換算常數 $k = 4.1868 \times 10^{-9}\text{ TJ/kcal}$：

1. **能量轉換（公升 → TJ）**：
   $$E = Q \times \text{NCV} \times k \quad [\text{TJ}]$$

2. **各溫室氣體排放量（kg）**（依排放源類型對應固定源或移動源之 $\text{EF}_g$，單位 $\text{kg/TJ}$）：
   $$M_{\text{CO}_2} = E \times \text{EF}_{\text{CO}_2}, \qquad M_{\text{CH}_4} = E \times \text{EF}_{\text{CH}_4}, \qquad M_{\text{N}_2\text{O}} = E \times \text{EF}_{\text{N}_2\text{O}}$$

3. **各氣體之 $\text{CO}_2$ 當量（$\text{kgCO}_2\text{e}$）**（逐氣體寫入 `inventory_result`，其中 $\text{GWP}_{\text{CH}_4,\text{fossil}} = 30$ 依附表四註 1）：
   $$\text{CO}_2\text{e}_{\text{CO}_2} = M_{\text{CO}_2} \times \text{GWP}_{\text{CO}_2}$$
   $$\text{CO}_2\text{e}_{\text{CH}_4} = M_{\text{CH}_4} \times \text{GWP}_{\text{CH}_4,\text{fossil}}$$
   $$\text{CO}_2\text{e}_{\text{N}_2\text{O}} = M_{\text{N}_2\text{O}} \times \text{GWP}_{\text{N}_2\text{O}}$$

4. **單筆燃料總排放量**：
   $$\text{CO}_2\text{e}_{\text{total}} = \text{CO}_2\text{e}_{\text{CO}_2} + \text{CO}_2\text{e}_{\text{CH}_4} + \text{CO}_2\text{e}_{\text{N}_2\text{O}} \quad [\text{kgCO}_2\text{e}]$$
   $$\text{tCO}_2\text{e} = \frac{\text{CO}_2\text{e}_{\text{total}}}{1{,}000}$$

-- 標準底稿來源資料：計算結果 JOIN 清洗資料 JOIN 原始資料 JOIN 據點 JOIN 係數（多表 JOIN）
-- 每筆 record 嚴格唯一一列；排放量依 record 加總（燃料有 CO2/CH4/N2O 三列）。
-- 若同一筆多氣體紀錄各氣體採用相同版本，輸出該版本字串；若不同氣體採用不同版本，依氣體排序合併標示。
WITH ordered AS (
    SELECT r.record_id,
           r.site_code,
           s.site_name,
           r.period_month,
           r.scope,
           r.category,
           r.item,
           r.activity_qty_std,
           c.unit_std,
           raw.voucher_no,
           r.factor_id,
           r.gas,
           COALESCE(r.factor_version, '') AS factor_version,
           ef.source_org,
           ef.source_doc,
           ef.ef_unit,
           ef.status AS ef_status,
           r.co2e_kg
    FROM inventory_result r
    JOIN activity_clean c    ON c.record_id = r.record_id
    JOIN activity_raw raw    ON raw.record_id = r.record_id
    JOIN sites s             ON s.site_code = r.site_code
    JOIN emission_factors ef ON ef.factor_id = r.factor_id
                            AND ef.gas = r.gas
                            AND ef.version = r.factor_version
    ORDER BY r.record_id, r.gas
)
SELECT record_id,
       site_code,
       site_name,
       period_month,
       scope,
       category,
       item,
       activity_qty_std,
       unit_std,
       voucher_no,
       factor_id,
       CASE
           WHEN MIN(factor_version) = MAX(factor_version) THEN MIN(factor_version)
           ELSE GROUP_CONCAT(gas || ':' || factor_version, ' / ')
       END AS factor_version,
       MIN(source_org)  AS source_org,
       MIN(source_doc)  AS source_doc,
       MIN(ef_unit)     AS ef_unit,
       GROUP_CONCAT(DISTINCT ef_status) AS factor_status,
       COUNT(*)         AS n_gas_rows,
       SUM(co2e_kg)     AS co2e_kg
FROM ordered
GROUP BY record_id, site_code, site_name, period_month, scope, category, item,
         activity_qty_std, unit_std, voucher_no, factor_id
ORDER BY record_id;

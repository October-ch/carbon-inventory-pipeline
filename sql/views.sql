-- =============================================================
-- 彙總 views：報表與對帳都從這裡取數，SQL 負責彙總與勾稽
-- =============================================================

-- 通過檢核、可入帳的活動量（JOIN 據點名稱與排放源設定）
DROP VIEW IF EXISTS v_activity_ok;
CREATE VIEW v_activity_ok AS
SELECT a.record_id,
       a.site_code,
       s.site_name,
       a.period_month,
       a.category,
       a.item,
       a.quantity_std,
       a.unit_std,
       es.scope,
       es.source_type,
       es.factor_id
FROM activity_clean a
JOIN sites s ON s.site_code = a.site_code
LEFT JOIN emission_sources es
       ON es.site_code = a.site_code AND es.category = a.category AND es.item = a.item
WHERE a.status = 'ok';

-- 據點 × 月份 × scope 排放量
DROP VIEW IF EXISTS v_monthly_by_site;
CREATE VIEW v_monthly_by_site AS
SELECT r.scope,
       r.site_code,
       s.site_name,
       r.period_month,
       COUNT(DISTINCT r.record_id) AS n_records,
       SUM(r.co2e_kg)              AS co2e_kg,
       SUM(r.co2e_kg) / 1000.0     AS co2e_t
FROM inventory_result r
JOIN sites s ON s.site_code = r.site_code
GROUP BY r.scope, r.site_code, s.site_name, r.period_month;

-- scope 合計（對帳用）
DROP VIEW IF EXISTS v_inventory_by_scope;
CREATE VIEW v_inventory_by_scope AS
SELECT scope,
       COUNT(DISTINCT record_id) AS n_records,
       COUNT(*)                  AS n_result_rows,
       SUM(co2e_kg)              AS co2e_kg,
       SUM(co2e_kg) / 1000.0     AS co2e_t
FROM inventory_result
GROUP BY scope;

-- 檢核紀錄彙總
DROP VIEW IF EXISTS v_validation_summary;
CREATE VIEW v_validation_summary AS
SELECT rule_id,
       error_type,
       severity,
       action,
       COUNT(*)                  AS n_logs,
       COUNT(DISTINCT record_id) AS n_records
FROM validation_log
GROUP BY rule_id, error_type, severity, action;

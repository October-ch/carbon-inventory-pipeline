-- 盤查摘要：依 scope、據點、月份彙總（tCO2e）
SELECT scope,
       site_code,
       site_name,
       period_month,
       n_records,
       co2e_kg,
       co2e_t
FROM v_monthly_by_site
ORDER BY scope, site_code, period_month;

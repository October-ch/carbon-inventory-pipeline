-- 計算輸入：通過檢核的活動量 JOIN 據點 JOIN 排放源設定（三表 JOIN）
-- 排放源用 LEFT JOIN，找不到設定的資料 source_id 會是 NULL，由 Python 記為 source_unmapped。
SELECT a.record_id,
       a.site_code,
       s.site_name,
       a.period_month,
       a.category,
       a.item,
       a.quantity_std,
       a.unit_std,
       es.source_id,
       es.scope,
       es.source_type,
       es.factor_id
FROM activity_clean a
JOIN sites s ON s.site_code = a.site_code
LEFT JOIN emission_sources es
       ON es.site_code = a.site_code
      AND es.category = a.category
      AND es.item = a.item
WHERE a.status = 'ok'
ORDER BY a.record_id;

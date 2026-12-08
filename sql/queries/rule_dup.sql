-- R-DUP：視窗函數找重複
-- 同一 site_code、period_month、category、item、quantity_std 的資料，
-- 以 record_id 排序，第 1 筆保留，其餘回傳為重複（kept_id 為被保留的那筆）。
WITH ranked AS (
    SELECT record_id,
           ROW_NUMBER()  OVER w AS rn,
           FIRST_VALUE(record_id) OVER w AS kept_id
    FROM activity_clean
    WHERE site_code IS NOT NULL
      AND period_month IS NOT NULL
      AND quantity_std IS NOT NULL
    WINDOW w AS (PARTITION BY site_code, period_month, category, item, quantity_std
                 ORDER BY record_id)
)
SELECT record_id, kept_id
FROM ranked
WHERE rn > 1
ORDER BY record_id;

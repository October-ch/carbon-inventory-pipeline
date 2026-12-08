-- R-MONTH：遞迴 CTE 產生盤查年度 12 個月日曆，
-- 與 monthly 型排放源交叉，找出「原始資料中完全沒有該月紀錄」的月份。
-- 只要該月有任何一筆紀錄（即使被其他規則排除）就不算缺月，避免重複記錄。
-- 參數：:year（例如 2025）
WITH RECURSIVE calendar(month_start, n) AS (
    SELECT printf('%04d-01-01', :year), 1
    UNION ALL
    SELECT date(month_start, '+1 month'), n + 1
    FROM calendar
    WHERE n < 12
),
monthly_sources AS (
    SELECT source_id, site_code, category, item
    FROM emission_sources
    WHERE expected_frequency = 'monthly'
)
SELECT s.source_id,
       s.site_code,
       substr(c.month_start, 1, 7) AS period_ym,
       s.category,
       s.item
FROM monthly_sources s
CROSS JOIN calendar c
WHERE NOT EXISTS (
    SELECT 1
    FROM activity_clean a
    WHERE a.site_code = s.site_code
      AND a.category = s.category
      AND a.item = s.item
      AND a.period_month = c.month_start
)
ORDER BY s.site_code, s.category, s.item, c.month_start;

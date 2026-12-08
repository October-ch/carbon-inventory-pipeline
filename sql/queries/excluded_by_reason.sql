-- 被排除的資料：依排除原因彙總
SELECT exclude_reason,
       COUNT(*) AS n_records,
       GROUP_CONCAT(record_id, ' ') AS record_ids
FROM (SELECT exclude_reason, record_id
      FROM activity_clean
      WHERE status = 'excluded'
      ORDER BY record_id)
GROUP BY exclude_reason
ORDER BY n_records DESC, exclude_reason;

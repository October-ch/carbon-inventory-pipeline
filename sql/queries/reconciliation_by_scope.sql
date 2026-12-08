-- 對帳用：SQL 依 scope 的 SUM
SELECT scope, n_records, n_result_rows, co2e_kg, co2e_t
FROM v_inventory_by_scope
ORDER BY scope;

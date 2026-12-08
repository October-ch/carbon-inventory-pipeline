-- 未核實／假設／pending 清單：每個係數（factor_id × gas）列一次
-- 範圍：排放源設定實際引用的係數、計算用到的 GWP、燃料熱值。
SELECT 'emission_factor' AS kind,
       ef.factor_id || ' / ' || ef.gas AS item,
       COALESCE(ef.ef_value, '') AS value,
       COALESCE(ef.ef_unit, '') AS unit,
       ef.status,
       COALESCE(ef.note, '') AS note
FROM emission_factors ef
JOIN factor_selection fs
  ON fs.factor_id = ef.factor_id
 AND fs.gas = ef.gas
 AND fs.version = ef.version
WHERE ef.status <> 'verified'
  AND ef.factor_id IN (SELECT DISTINCT factor_id FROM emission_sources)
UNION ALL
SELECT 'gwp',
       g.gas,
       g.gwp,
       '',
       g.status,
       COALESCE(g.note, '')
FROM gwp g
WHERE g.status <> 'verified'
UNION ALL
SELECT 'heating_value',
       h.fuel || ' / ' || h.year,
       COALESCE(h.ncv_kcal_per_l, ''),
       'kcal/L',
       h.status,
       COALESCE(h.source, '')
FROM heating_values h
WHERE h.status <> 'verified'
ORDER BY 1, 2;

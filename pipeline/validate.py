"""validate：資料品質檢核規則，結果寫入 validation_log 並更新 activity_clean.status。

規則依序執行（一筆資料可能被多條規則記錄，第一個 error 決定 exclude_reason）：
- R-DUP     重複資料（SQL 視窗函數 ROW_NUMBER，見 sql/queries/rule_dup.sql）
- R-MISSING 數量空白
- R-NEG     數量為負
- R-MAG     數量級異常（中位數比較；可疑者不自動換算，排除待人工覆核）
- R-MONTH   monthly 排放源缺月（SQL 遞迴 CTE 日曆，見 sql/queries/rule_month.sql）

重要：本模組只讀資料庫，不讀任何「答案表」（injected_errors_key.csv）。
"""
from collections import defaultdict
from statistics import median

from .config import (INVENTORY_YEAR, MAG_MIN_POINTS, MAG_OUTLIER_RATIO,
                     MAG_SUSPECT_RATIO, to_decimal)
from .db import exclude, log, query


def rule_dup(conn):
    """R-DUP：同據點、月份、類別、項目、數量完全相同 → 保留最小 record_id，其餘排除。"""
    hits = query(conn, "rule_dup")
    for h in hits:
        log(conn, h["record_id"], "R-DUP", "duplicate", "error", "excluded",
            f"與 {h['kept_id']} 的據點、月份、項目、數量完全相同，保留 {h['kept_id']}")
        exclude(conn, h["record_id"], "duplicate")
    return len(hits)


def rule_missing(conn):
    """R-MISSING：原始數量為空白 → 排除。"""
    rows = conn.execute(
        "SELECT c.record_id FROM activity_clean c JOIN activity_raw r ON r.record_id = c.record_id "
        "WHERE TRIM(COALESCE(r.quantity, '')) = '' ORDER BY c.record_id").fetchall()
    for r in rows:
        log(conn, r["record_id"], "R-MISSING", "missing_value", "error", "excluded", "數量空白")
        exclude(conn, r["record_id"], "missing_value")
    return len(rows)


def rule_negative(conn):
    """R-NEG：數量 < 0 → 排除。"""
    rows = conn.execute(
        "SELECT record_id, quantity_std FROM activity_clean "
        "WHERE quantity_std < 0 ORDER BY record_id").fetchall()
    for r in rows:
        log(conn, r["record_id"], "R-NEG", "negative_value", "error", "excluded",
            f"數量為負值：{to_decimal(r['quantity_std'])}")
        exclude(conn, r["record_id"], "negative_value")
    return len(rows)


def _event_items(conn):
    """回傳 event 型排放源的 (category, item) 集合（R-MAG 跳過這些項目）。"""
    return {(r["category"], r["item"]) for r in conn.execute(
        "SELECT DISTINCT category, item FROM emission_sources WHERE expected_frequency = 'event'")}


def rule_magnitude(conn):
    """R-MAG：每個 (site_code, item, unit_std) 序列以中位數 m 比較。

    - 只用目前 status='ok' 的資料（已排除重複／空白／負值，且已完成 MWh 換算）。
    - 有效筆數 < 6 或 event 型項目不檢查。
    - 數量 > 10×m → outlier；數量 < m/100 → unit_magnitude_suspect（不自動換算）。
    """
    events = _event_items(conn)
    series = defaultdict(list)
    for r in conn.execute(
            "SELECT record_id, site_code, category, item, unit_std, quantity_std FROM activity_clean "
            "WHERE status = 'ok' AND quantity_std IS NOT NULL ORDER BY record_id"):
        if (r["category"], r["item"]) in events:
            continue
        series[(r["site_code"], r["item"], r["unit_std"])].append((r["record_id"], to_decimal(r["quantity_std"])))

    n = 0
    for (site, item, unit), points in sorted(series.items()):
        if len(points) < MAG_MIN_POINTS:
            continue
        m = median(q for _, q in points)
        if m <= 0:
            continue
        for rid, q in points:
            if q > MAG_OUTLIER_RATIO * m:
                etype, detail = "outlier", f"{q} {unit} > 10 × 中位數 {m}（{site} {item}）"
            elif q < m / MAG_SUSPECT_RATIO:
                etype, detail = "unit_magnitude_suspect", f"{q} {unit} < 中位數 {m} / 100（{site} {item}），疑似單位錯誤，待覆核"
            else:
                continue
            log(conn, rid, "R-MAG", etype, "error", "excluded", detail)
            exclude(conn, rid, etype)
            n += 1
    return n


def rule_month(conn, year=INVENTORY_YEAR):
    """R-MONTH：monthly 排放源在盤查年度中「原始資料完全沒有紀錄」的月份 → error（record_id 為 NULL）。"""
    gaps = query(conn, "rule_month", {"year": year})
    for g in gaps:
        log(conn, None, "R-MONTH", "missing_month", "error", "flagged",
            f"{g['site_code']} {g['period_ym']} {g['category']}/{g['item']}：原始資料無此月紀錄（{g['source_id']}）")
    return len(gaps)


RULES = [("R-DUP", rule_dup), ("R-MISSING", rule_missing), ("R-NEG", rule_negative),
         ("R-MAG", rule_magnitude), ("R-MONTH", rule_month)]


def validate_all(conn):
    """依序執行所有規則，回傳 {rule_id: 命中數}。"""
    return {rule_id: fn(conn) for rule_id, fn in RULES}

"""export：把資料庫內容輸出成報表（reports/）。

輸出檔：
- inventory_summary.csv / .md  依 scope、據點、月份彙總（tCO2e）
- validation_log.csv           檢核紀錄
- reconciliation.csv           SQL SUM vs Python Decimal 合計（依 scope）
- standard_worksheet.csv       標準底稿（欄位與順序對齊原型 data/模擬盤查底稿.csv）
- review_decisions.csv         人工覆核決策紀錄（依 decision_id 排序）
- factor_snapshot.csv          本次執行採用之係數版本快照（依 factor_id, gas 排序）
- run_summary.md               執行摘要、排除筆數、人工覆核、係數版本、未核實／假設／pending 清單

為了冪等（同輸入重跑報表 hash 相同），報表不寫入執行時間戳；時間戳只存在 DB。
"""
import csv
from decimal import Decimal
from pathlib import Path

from .config import ROOT, fmt_dec, to_decimal, write_csv
from .db import query

PROTOTYPE_WORKSHEET = ROOT / "data" / "模擬盤查底稿.csv"
DEFAULT_WORKSHEET_FIELDS = ["record_id", "site_code", "period_month", "scope", "category", "item",
                            "activity_qty", "activity_unit", "factor_id", "factor_version", "co2e_kg"]
REVIEW_DECISION_FIELDS = [
    "decision_id", "record_id", "error_type", "decision", "original_quantity",
    "corrected_quantity", "corrected_unit", "reason", "reviewer", "decided_at",
    "applied", "reject_reason",
]
FACTOR_SNAPSHOT_FIELDS = [
    "run_id", "factor_id", "gas", "version", "ef_value",
    "ef_unit", "activity_unit", "status", "source_doc",
]
SHEET_BY_CATEGORY = {"用電": "用電底稿", "燃料": "燃料底稿", "冷媒": "冷媒底稿", "差旅": "差旅底稿"}
SCOPE_LABEL = {1: "Scope 1", 2: "Scope 2", 3: "Scope 3 / 類別6"}
UNIT_LABEL = {"pkm": "人公里"}
TOLERANCE = Decimal("1e-6")


def _plain(d):
    """Decimal → 不含科學記號、不含多餘尾零的字串。"""
    return format(Decimal(d).normalize(), "f")


def worksheet_fields():
    """讀取原型底稿的欄位名稱與順序；找不到就用預設欄位。回傳 (fields, aligned)。"""
    if PROTOTYPE_WORKSHEET.exists():
        with open(PROTOTYPE_WORKSHEET, encoding="utf-8-sig", newline="") as f:
            return next(csv.reader(f)), True
    return DEFAULT_WORKSHEET_FIELDS, False


def write_inventory_summary(conn, out_dir):
    rows = query(conn, "summary_scope_site_month")
    out = [{"scope": r["scope"], "site_code": r["site_code"], "site_name": r["site_name"],
            "period_month": r["period_month"], "n_records": r["n_records"],
            "co2e_t": fmt_dec(to_decimal(r["co2e_t"]), 6)} for r in rows]
    write_csv(out_dir / "inventory_summary.csv",
              ["scope", "site_code", "site_name", "period_month", "n_records", "co2e_t"], out)
    by_scope = query(conn, "reconciliation_by_scope")
    lines = ["# 盤查摘要（tCO2e）", "",
             "> 僅含通過檢核且有係數可計算的資料；缺係數或熱值的項目未計入，詳見 run_summary.md。", "",
             "## 依 scope", "", "| scope | 筆數 | tCO2e |", "|---|---:|---:|"]
    lines += [f"| {r['scope']} | {r['n_records']} | {fmt_dec(to_decimal(r['co2e_t']), 6)} |" for r in by_scope]
    lines += ["", "## 依 scope × 據點 × 月份", "", "| scope | 據點 | 月份 | 筆數 | tCO2e |", "|---|---|---|---:|---:|"]
    lines += [f"| {r['scope']} | {r['site_code']} {r['site_name']} | {r['period_month'][:7]} | {r['n_records']} | "
              f"{r['co2e_t']} |" for r in out]
    (out_dir / "inventory_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_validation_log(conn, out_dir):
    fields = ["log_id", "record_id", "rule_id", "error_type", "severity", "action", "detail", "review_status"]
    rows = [dict(r) for r in conn.execute(f"SELECT {', '.join(fields)} FROM validation_log ORDER BY log_id")]
    write_csv(out_dir / "validation_log.csv", fields, rows)


def reconciliation(conn, py_totals):
    """SQL（v_inventory_by_scope）與 Python Decimal 依 scope 比對。回傳報表列。"""
    sql_totals = {r["scope"]: to_decimal(r["co2e_kg"]) for r in query(conn, "reconciliation_by_scope")}
    rows = []
    for scope in sorted(set(sql_totals) | set(py_totals)):
        s = sql_totals.get(scope, Decimal(0))
        p = py_totals.get(scope, Decimal(0))
        diff = abs(s - p)
        rows.append({"scope": scope, "sql_sum_kg": str(s), "python_decimal_kg": fmt_dec(p, 9),
                     "abs_diff_kg": f"{diff:.3E}", "within_1e-6": "PASS" if diff < TOLERANCE else "FAIL"})
    s_all = sum(sql_totals.values(), Decimal(0))
    p_all = sum(py_totals.values(), Decimal(0))
    d_all = abs(s_all - p_all)
    rows.append({"scope": "total", "sql_sum_kg": str(s_all), "python_decimal_kg": fmt_dec(p_all, 9),
                 "abs_diff_kg": f"{d_all:.3E}", "within_1e-6": "PASS" if d_all < TOLERANCE else "FAIL"})
    return rows


def write_reconciliation(conn, py_totals, out_dir):
    rows = reconciliation(conn, py_totals)
    write_csv(out_dir / "reconciliation.csv",
              ["scope", "sql_sum_kg", "python_decimal_kg", "abs_diff_kg", "within_1e-6"], rows)
    return rows


def worksheet_rows(conn, results):
    """組出標準底稿列（每筆 record 一列）。排放量用 Python Decimal 結果，不用 SQL 浮點和。"""
    dec_by_record = {}
    for r in results:
        dec_by_record[r["record_id"]] = dec_by_record.get(r["record_id"], Decimal(0)) + r["co2e_kg"]
    rows = []
    for m in query(conn, "standard_worksheet"):
        qty = to_decimal(m["activity_qty_std"])
        co2e = dec_by_record[m["record_id"]]
        factor = co2e / qty if qty else Decimal(0)      # 有效係數 kgCO2e/單位（燃料為三氣體合計）
        unit = UNIT_LABEL.get(m["unit_std"], m["unit_std"])
        y, mo = int(m["period_month"][:4]), m["period_month"][5:7]
        rows.append({
            # 原型欄位
            "row_id": m["record_id"],
            "sheet": SHEET_BY_CATEGORY.get(m["category"], m["category"]),
            "month": f"{y - 1911}/{mo}",
            "item": f"{m['site_name']} {m['item']}",
            "category": str(m["scope"]),
            "scope": SCOPE_LABEL.get(m["scope"], f"Scope {m['scope']}"),
            "activity": _plain(qty),
            "unit": unit,
            "factor": _plain(factor),
            "factor_unit": f"kgCO₂e/{unit}",
            "document": m["voucher_no"],
            "source": f"{m['source_org']}｜{m['source_doc']}（{m['factor_status']}）",
            # 預設欄位（找不到原型時使用）
            "record_id": m["record_id"], "site_code": m["site_code"], "period_month": m["period_month"],
            "activity_qty": _plain(qty), "activity_unit": m["unit_std"], "factor_id": m["factor_id"],
            "co2e_kg": fmt_dec(co2e, 6),
            "factor_version": f"{m['factor_id']}｜{m['factor_version']}",
            # 供 Excel 獨立對帳判定單一係數與保留未四捨五入精度（write_csv 會忽略額外鍵）
            "n_gas_rows": m["n_gas_rows"],
            "co2e_kg_raw": _plain(co2e),
        })
    return rows


def write_standard_worksheet(conn, results, out_dir, rows=None):
    fields, aligned = worksheet_fields()
    wrows = rows if rows is not None else worksheet_rows(conn, results)
    write_csv(out_dir / "standard_worksheet.csv", fields, wrows)
    return aligned


def write_review_decisions(conn, out_dir):
    """輸出人工覆核決策紀錄 review_decisions.csv（依 decision_id 排序）。"""
    rows = [
        {k: ("" if r[k] is None else r[k]) for k in REVIEW_DECISION_FIELDS}
        for r in conn.execute(
            f"SELECT {', '.join(REVIEW_DECISION_FIELDS)} FROM review_decision ORDER BY decision_id"
        )
    ]
    write_csv(Path(out_dir) / "review_decisions.csv", REVIEW_DECISION_FIELDS, rows)
    return rows


def write_factor_snapshot(conn, out_dir):
    """輸出本次選用係數快照 factor_snapshot.csv（依 factor_id, gas 排序）。"""
    rows = [
        {k: ("" if r[k] is None else r[k]) for k in FACTOR_SNAPSHOT_FIELDS}
        for r in conn.execute(
            f"SELECT {', '.join(FACTOR_SNAPSHOT_FIELDS)} FROM run_factor_snapshot ORDER BY factor_id, gas"
        )
    ]
    write_csv(Path(out_dir) / "factor_snapshot.csv", FACTOR_SNAPSHOT_FIELDS, rows)
    return rows


def write_run_summary(conn, meta, recon_rows, eval_result, out_dir,
                      review_summary=None, excel_recon_counts=None):
    """run_summary.md：執行資訊、排放量、人工覆核、排除筆數、缺月、係數版本、未核實清單。"""
    L = ["# 執行摘要（run_summary）", ""]
    if meta["status"] == "incomplete":
        L += ["> [!WARNING]", "> 本次執行狀態為 **incomplete**：部分資料因缺係數或熱值未計算，總量不完整。", ""]
    L += ["## 執行資訊", "", "| 欄位 | 值 |", "|---|---|"]
    for k in ("run_id", "git_commit", "input_sha256", "status", "n_rows_raw", "n_ok", "n_excluded", "n_missing_factor"):
        L.append(f"| {k} | {meta[k]} |")
    L += ["", "（執行時間 started_at 只記錄在資料庫 run_metadata，報表不含時間戳以確保冪等。）", ""]

    L += ["## 排放量（依 scope）", "", "| scope | 筆數 | tCO2e |", "|---|---:|---:|"]
    for r in query(conn, "reconciliation_by_scope"):
        L.append(f"| {r['scope']} | {r['n_records']} | {fmt_dec(to_decimal(r['co2e_t']), 6)} |")
    ok = all(r["within_1e-6"] == "PASS" for r in recon_rows)
    L.append("")
    L.append(f"SQL 與 Python Decimal 對帳：{'全部 PASS' if ok else '有 FAIL，請檢查 reconciliation.csv'}")
    if excel_recon_counts is not None:
        n_indep, n_non_indep = excel_recon_counts
        L.append(
            f"Excel 獨立對帳（reconciliation_workbook.xlsx）：單一係數可獨立重算 {n_indep} 筆、"
            f"多氣體燃料列無法以單一乘式重算 {n_non_indep} 筆。"
        )
    L.append("")

    rev = review_summary or {"applied": 0, "rejected": 0, "by_decision": {}}
    by_dec = rev.get("by_decision", {})
    L += [
        "## 人工覆核",
        "",
        f"- 套用筆數：{rev['applied']}（accept_exclusion: {by_dec.get('accept_exclusion', 0)}、"
        f"correct: {by_dec.get('correct', 0)}、reinstate: {by_dec.get('reinstate', 0)}）",
        f"- 拒絕筆數：{rev['rejected']}",
        "- 明細見 review_decisions.csv（原始 activity_raw 永不修改）",
        "",
    ]

    L += ["## 被排除筆數（依原因）", "", "| 原因 | 筆數 | record_id |", "|---|---:|---|"]
    for r in query(conn, "excluded_by_reason"):
        L.append(f"| {r['exclude_reason']} | {r['n_records']} | {r['record_ids']} |")

    months = conn.execute("SELECT detail FROM validation_log WHERE error_type = 'missing_month' ORDER BY log_id").fetchall()
    L += ["", "## 缺月（R-MONTH）", ""]
    L += [f"- {m['detail']}" for m in months] or ["- 無"]

    snaps = conn.execute(
        "SELECT factor_id, gas, version, ef_value, ef_unit, status "
        "FROM run_factor_snapshot ORDER BY factor_id, gas"
    ).fetchall()
    L += [
        "",
        "## 本次使用的係數版本",
        "",
        "| factor_id | gas | 版本 | 值 | 單位 | 狀態 |",
        "|---|---|---|---|---|---|",
    ]
    for s in snaps:
        L.append(
            f"| {s['factor_id']} | {s['gas']} | {s['version'] or '（未標示）'} | "
            f"{s['ef_value'] or '（空白）'} | {s['ef_unit'] or ''} | {s['status']} |"
        )

    L += ["", "## 未核實／假設／pending 清單（每個係數列一次）", "",
          "| 類型 | 項目 | 值 | 單位 | 狀態 | 說明 |", "|---|---|---|---|---|---|"]
    for r in query(conn, "unverified_factors"):
        L.append(f"| {r['kind']} | {r['item']} | {r['value'] or '（空白）'} | {r['unit']} | {r['status']} | {r['note']} |")
    L += ["", "排放源設定（config/emission_sources.csv）全部屬假設，說明見 docs/DECISIONS.md。"]

    if eval_result:
        L += ["", "## 偵測率摘要", "", f"- false positive：{eval_result['fp_count']} / {eval_result['n_flagged']}"
              f"（{fmt_dec(eval_result['fp_rate'] * 100, 2)}%）", "- 詳見 detection_report.md"]
    (Path(out_dir) / "run_summary.md").write_text("\n".join(L) + "\n", encoding="utf-8")

"""evaluate：用注入錯誤答案表（injected_errors_key.csv）計算偵測率。

隔離原則：答案表**只在這個模組**被讀取，而且是在所有檢核與計算都完成之後。
檢核邏輯（normalize / validate）完全看不到答案表，測試會檢查這一點。

偵測判定：
- 有 record_id 的錯誤：validation_log 中同一 record_id 有對應 error_type 的紀錄即算偵測到。
- missing_month：比對 (據點, 年月, 類別/項目)。event 型排放源（冷媒、飛機）本來就不是每月發生，
  缺一筆在設計上無法偵測，報告中標註並同時列出含與不含的偵測率。
- false positive：被標為 error（資料品質規則，不含計算階段的 factor_missing 等）但不在答案表的項目。
"""
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .config import CALC_ERROR_TYPES, fmt_dec, read_csv, write_csv

# 答案表 error_type → 管線 validation_log.error_type
KEY_TO_LOG = {
    "duplicate": "duplicate",
    "missing_value": "missing_value",
    "negative_value": "negative_value",
    "date_format": "date_format",
    "site_name_variant": "site_alias_normalized",
    "unit_mwh_convertible": "unit_mwh_convertible",
    "outlier": "outlier",
    "unit_magnitude_suspect": "unit_magnitude_suspect",
}
ORDER = list(KEY_TO_LOG) + ["missing_month"]
_KEY_MONTH = re.compile(r"^(\S+) (\d{4}-\d{2}) (.+?)/(.+?) 整筆缺漏")
_LOG_MONTH = re.compile(r"^(\S+) (\d{4}-\d{2}) (.+?)/(.+?)：")


def _rate(detected, injected):
    return None if injected == 0 else Decimal(detected) / Decimal(injected)


def evaluate(conn, key_path):
    """計算偵測率。回傳 dict：rows（報表列）、rates（{類型: 比率}）、fp 相關數字。"""
    key = read_csv(key_path)
    name_to_code = {r["site_name"]: r["site_code"] for r in conn.execute("SELECT * FROM sites")}
    monthly = {(r["site_code"], r["category"], r["item"]) for r in conn.execute(
        "SELECT site_code, category, item FROM emission_sources WHERE expected_frequency = 'monthly'")}

    logs = conn.execute("SELECT record_id, rule_id, error_type, severity, detail FROM validation_log "
                        "ORDER BY log_id").fetchall()
    logged = {(l["record_id"], l["error_type"]) for l in logs if l["record_id"] and l["rule_id"] != "H-REVIEW"}
    month_logs = set()
    for l in logs:
        if l["error_type"] == "missing_month" and (m := _LOG_MONTH.match(l["detail"] or "")):
            month_logs.add(m.groups())

    stats = defaultdict(lambda: {"injected": 0, "detected": 0, "missed_ids": []})
    key_errors_by_record = defaultdict(set)
    key_months, undetectable = set(), []
    for k in key:
        etype = k["error_type"]
        if etype == "missing_month":
            m = _KEY_MONTH.match(k["description"])
            site, ym, cat, item = m.groups()
            code = name_to_code.get(site, site)
            key_months.add((code, ym, cat, item))
            label = f"{code} {ym} {cat}/{item}"
            s_all = stats["missing_month"]
            s_all["injected"] += 1
            hit = (code, ym, cat, item) in month_logs
            s_all["detected"] += hit
            if not hit:
                s_all["missed_ids"].append(label)
            if (code, cat, item) in monthly:
                s = stats["missing_month（可偵測者）"]
                s["injected"] += 1
                s["detected"] += hit
                if not hit:
                    s["missed_ids"].append(label)
            else:
                undetectable.append(label)
        else:
            log_type = KEY_TO_LOG.get(etype, etype)
            key_errors_by_record[k["record_id"]].add(log_type)
            s = stats[etype]
            s["injected"] += 1
            hit = (k["record_id"], log_type) in logged
            s["detected"] += hit
            if not hit:
                s["missed_ids"].append(k["record_id"])
    stats.setdefault("missing_month（可偵測者）", {"injected": 0, "detected": 0, "missed_ids": []})

    # false positives：資料品質 error（不含計算階段錯誤與人工覆核 H-REVIEW 紀錄）但答案表沒有對應
    err_by_record = defaultdict(set)
    for l in logs:
        if (l["severity"] == "error" and l["record_id"]
                and l["error_type"] not in CALC_ERROR_TYPES
                and l["rule_id"] != "H-REVIEW"):
            err_by_record[l["record_id"]].add(l["error_type"])
    fp_items = [rid for rid, types in sorted(err_by_record.items())
                if not (types & key_errors_by_record.get(rid, set()))]
    fp_items += [f"{c} {ym} {cat}/{it}" for (c, ym, cat, it) in sorted(month_logs) if (c, ym, cat, it) not in key_months]
    n_flagged = len(err_by_record) + len(month_logs)
    fp_rate = _rate(len(fp_items), n_flagged) or Decimal(0)

    rows, rates = [], {}
    for etype in ORDER + ["missing_month（可偵測者）"]:
        if etype not in stats:
            continue
        s = stats[etype]
        r = _rate(s["detected"], s["injected"])
        rates[etype] = r
        note = ""
        if etype == "missing_month" and undetectable:
            note = "含設計上無法偵測者：" + "、".join(undetectable)
        elif etype == "missing_month（可偵測者）":
            note = "僅計 monthly 排放源；event 型（冷媒、飛機）缺月設計上無法偵測"
        rows.append({"error_type": etype, "injected": s["injected"], "detected": s["detected"],
                     "missed": s["injected"] - s["detected"],
                     "detection_rate": "" if r is None else fmt_dec(r, 4),
                     "missed_items": " ".join(s["missed_ids"]), "note": note})

    all_types = [t for t in ORDER if t in stats]
    tot_inj = sum(stats[t]["injected"] for t in all_types)
    tot_det = sum(stats[t]["detected"] for t in all_types)
    n_undet = len(undetectable)
    rows.append({"error_type": "合計（含設計上無法偵測）", "injected": tot_inj, "detected": tot_det,
                 "missed": tot_inj - tot_det, "detection_rate": fmt_dec(_rate(tot_det, tot_inj) or 0, 4),
                 "missed_items": "", "note": ""})
    rows.append({"error_type": "合計（不含設計上無法偵測）", "injected": tot_inj - n_undet, "detected": tot_det,
                 "missed": tot_inj - n_undet - tot_det,
                 "detection_rate": fmt_dec(_rate(tot_det, tot_inj - n_undet) or 0, 4),
                 "missed_items": "", "note": ""})
    rows.append({"error_type": "false_positive", "injected": "", "detected": len(fp_items), "missed": "",
                 "detection_rate": fmt_dec(fp_rate, 4), "missed_items": " ".join(fp_items),
                 "note": f"FP 率 = FP 數 / 被標為 error 的項目數（{n_flagged}）"})
    return {"rows": rows, "rates": rates, "fp_count": len(fp_items), "fp_items": fp_items,
            "fp_rate": fp_rate, "n_flagged": n_flagged, "undetectable": undetectable}


FIELDS = ["error_type", "injected", "detected", "missed", "detection_rate", "missed_items", "note"]


def write_reports(result, out_dir):
    """輸出 detection_report.csv 與 detection_report.md。"""
    out_dir = Path(out_dir)
    write_csv(out_dir / "detection_report.csv", FIELDS, result["rows"])
    lines = ["# 偵測率報告", "",
             "以注入錯誤答案表比對管線的檢核結果。答案表只在本階段讀取，檢核邏輯不讀取。", "",
             "| 錯誤類型 | 注入 | 偵測到 | 漏掉 | 偵測率 | 備註 |", "|---|---:|---:|---:|---:|---|"]
    for r in result["rows"]:
        note = r["note"] or (f"項目：{r['missed_items']}" if r["missed_items"] else "")
        lines.append(f"| {r['error_type']} | {r['injected']} | {r['detected']} | {r['missed']} | "
                     f"{r['detection_rate']} | {note} |")
    lines += ["", "- 偵測率以 0～1 表示（1.0000 = 100%）。",
              "- false_positive 列的「偵測到」欄為 FP 數；偵測率欄為 FP 率。",
              "- 計算階段的 factor_missing／source_unmapped／unit_mismatch 屬設定完整性問題，不計入 FP。"]
    if result["undetectable"]:
        lines.append("- 設計上無法偵測（event 型排放源缺月）：" + "、".join(result["undetectable"]))
    (out_dir / "detection_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

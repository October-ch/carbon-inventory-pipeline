"""compare_factors：係數版本比較（影響分析）。

執行方式：
    python -m pipeline.compare_factors --raw data/sim_raw/activity_raw.csv --config-dir config --factor EF-ELE-114 --old V1 --new V2 --out reports/

規則：
- 分別以 {factor_id: old_version} 與 {factor_id: new_version} 執行管線至 out_dir/_compare/old|new/，
  絕不覆蓋 out_dir 下的主報表。
- 若任一氣體的 ef_unit 或 activity_unit 不同，標示「不可直接比較」且不算百分比。
- 百分比變動公式固定為 pct_diff = (new - old) / old（分母為 old）；old = 0 時標示「不可計算」。
- 附說明文字：「數值差異不代表哪個版本較正確；不會改寫既有盤查結果」。
"""
import argparse
import re
import sqlite3
from decimal import Decimal
from pathlib import Path

from .config import CONFIG_DIR, INVENTORY_YEAR, fmt_dec, to_decimal, write_csv
from .run import run_pipeline

DISCLAIMER = "數值差異不代表哪個版本較正確；不會改寫既有盤查結果"
IMPACT_CSV_FIELDS = [
    "row_type",
    "scope",
    "gas",
    "old_ef_value",
    "new_ef_value",
    "old_ef_unit",
    "new_ef_unit",
    "old_activity_unit",
    "new_activity_unit",
    "old_status",
    "new_status",
    "old_kg",
    "new_kg",
    "diff_kg",
    "pct_diff",
    "pct_denominator",
    "n_affected_records",
    "note",
]


def _safe_token(text) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(text))


def _load_snapshot_for_factor(db_path, factor_id) -> dict[str, dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM run_factor_snapshot WHERE factor_id = ? ORDER BY gas",
            (factor_id,),
        ).fetchall()
        affected = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT record_id FROM inventory_result WHERE factor_id = ?",
                (factor_id,),
            )
        }
        return {r["gas"]: dict(r) for r in rows}, affected
    finally:
        conn.close()


def compare(raw_path, factor_id, old_version, new_version, out_dir, config_dir=CONFIG_DIR,
            sites_path=None, review_path=None, heating_values_path=None, year=INVENTORY_YEAR,
            emission_factors_path=None) -> dict:
    """比較同一 factor_id 兩個版本對各 Scope 與總排放量的影響，輸出 .csv 與 .md。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    old_dir = out_dir / "_compare" / "old"
    new_dir = out_dir / "_compare" / "new"
    old_db = old_dir / "pipeline.db"
    new_db = new_dir / "pipeline.db"

    old_summary = run_pipeline(
        raw_path=raw_path,
        db_path=old_db,
        out_dir=old_dir,
        sites_path=sites_path,
        config_dir=config_dir,
        heating_values_path=heating_values_path,
        year=year,
        review_path=review_path,
        factor_overrides={factor_id: old_version},
        emission_factors_path=emission_factors_path,
    )
    new_summary = run_pipeline(
        raw_path=raw_path,
        db_path=new_db,
        out_dir=new_dir,
        sites_path=sites_path,
        config_dir=config_dir,
        heating_values_path=heating_values_path,
        year=year,
        review_path=review_path,
        factor_overrides={factor_id: new_version},
        emission_factors_path=emission_factors_path,
    )

    old_snaps, old_rids = _load_snapshot_for_factor(old_db, factor_id)
    new_snaps, new_rids = _load_snapshot_for_factor(new_db, factor_id)
    n_affected_records = len(old_rids | new_rids)

    gases = sorted(set(old_snaps) | set(new_snaps))
    comparable = bool(gases)
    factor_rows = []
    for gas in gases:
        o = old_snaps.get(gas)
        n = new_snaps.get(gas)
        o_unit = (o["ef_unit"] or "") if o else ""
        n_unit = (n["ef_unit"] or "") if n else ""
        o_act = (o["activity_unit"] or "") if o else ""
        n_act = (n["activity_unit"] or "") if n else ""
        o_val_str = (o["ef_value"] or "") if o else ""
        n_val_str = (n["ef_value"] or "") if n else ""
        o_status = (o["status"] or "") if o else ""
        n_status = (n["status"] or "") if n else ""

        gas_comp = (o is not None and n is not None and o_unit == n_unit and o_act == n_act)
        if not gas_comp:
            comparable = False
            pct_str = "不可直接比較"
            denom_str = "不可直接比較"
            note_str = f"不可直接比較（單位或活動單位不同：{o_unit}/{o_act} vs {n_unit}/{n_act}）；{DISCLAIMER}"
        else:
            o_dec = to_decimal(o_val_str)
            n_dec = to_decimal(n_val_str)
            denom_str = "old"
            if o_dec is None or n_dec is None or o_dec == 0:
                pct_str = "不可計算"
            else:
                pct_str = f"{fmt_dec(((n_dec - o_dec) / o_dec) * Decimal(100), 4)}%"
            note_str = f"pct_diff = (new - old) / old（分母為 old）；{DISCLAIMER}"

        factor_rows.append({
            "gas": gas,
            "old_version": old_version,
            "new_version": new_version,
            "old_ef_value": o_val_str,
            "new_ef_value": n_val_str,
            "old_ef_unit": o_unit,
            "new_ef_unit": n_unit,
            "old_activity_unit": o_act,
            "new_activity_unit": n_act,
            "old_status": o_status,
            "new_status": n_status,
            "comparable": gas_comp,
            "pct_diff": pct_str,
            "pct_denominator": denom_str,
            "note": note_str,
        })

    old_totals = old_summary["py_totals"]
    new_totals = new_summary["py_totals"]
    scope_rows = []
    for sc in (1, 2, 3, "total"):
        if sc == "total":
            old_v = sum(old_totals.values(), Decimal(0))
            new_v = sum(new_totals.values(), Decimal(0))
        else:
            old_v = old_totals.get(sc, Decimal(0))
            new_v = new_totals.get(sc, Decimal(0))
        diff_v = new_v - old_v

        if not comparable:
            pct_str = "不可直接比較"
            pct_ratio = None
            denom_str = "不可直接比較"
            note_str = f"不可直接比較（係數單位或活動單位不同，不算百分比）；{DISCLAIMER}"
        elif old_v == 0:
            pct_str = "不可計算"
            pct_ratio = None
            denom_str = "old"
            note_str = f"old=0 不可計算（公式 (new-old)/old，分母為 old）；{DISCLAIMER}"
        else:
            pct_ratio = diff_v / old_v
            pct_str = f"{fmt_dec(pct_ratio * Decimal(100), 4)}%"
            denom_str = "old"
            note_str = f"pct_diff = (new - old) / old（分母為 old）；{DISCLAIMER}"

        scope_rows.append({
            "scope": sc,
            "old_kg": fmt_dec(old_v, 6),
            "new_kg": fmt_dec(new_v, 6),
            "diff_kg": fmt_dec(diff_v, 6),
            "pct_diff": pct_str,
            "pct_denominator": denom_str,
            "old_kg_dec": old_v,
            "new_kg_dec": new_v,
            "diff_kg_dec": diff_v,
            "pct_ratio": pct_ratio,
            "note": note_str,
        })

    stem = f"factor_impact_{_safe_token(factor_id)}_{_safe_token(old_version)}_vs_{_safe_token(new_version)}"
    csv_path = out_dir / f"{stem}.csv"
    md_path = out_dir / f"{stem}.md"

    csv_rows = []
    for fr in factor_rows:
        csv_rows.append({
            "row_type": "factor",
            "scope": "",
            "gas": fr["gas"],
            "old_ef_value": fr["old_ef_value"],
            "new_ef_value": fr["new_ef_value"],
            "old_ef_unit": fr["old_ef_unit"],
            "new_ef_unit": fr["new_ef_unit"],
            "old_activity_unit": fr["old_activity_unit"],
            "new_activity_unit": fr["new_activity_unit"],
            "old_status": fr["old_status"],
            "new_status": fr["new_status"],
            "old_kg": "",
            "new_kg": "",
            "diff_kg": "",
            "pct_diff": fr["pct_diff"],
            "pct_denominator": fr["pct_denominator"],
            "n_affected_records": n_affected_records,
            "note": fr["note"],
        })
    for sr in scope_rows:
        csv_rows.append({
            "row_type": "scope",
            "scope": str(sr["scope"]),
            "gas": "",
            "old_ef_value": "",
            "new_ef_value": "",
            "old_ef_unit": "",
            "new_ef_unit": "",
            "old_activity_unit": "",
            "new_activity_unit": "",
            "old_status": "",
            "new_status": "",
            "old_kg": sr["old_kg"],
            "new_kg": sr["new_kg"],
            "diff_kg": sr["diff_kg"],
            "pct_diff": sr["pct_diff"],
            "pct_denominator": sr["pct_denominator"],
            "n_affected_records": n_affected_records,
            "note": sr["note"],
        })
    write_csv(csv_path, IMPACT_CSV_FIELDS, csv_rows)

    md = [
        f"# 係數版本影響分析：{factor_id}（{old_version} vs {new_version}）",
        "",
        f"> {DISCLAIMER}",
        "",
        f"- 比較係數：`{factor_id}`",
        f"- 舊版（old）：`{old_version}`｜新版（new）：`{new_version}`",
        f"- 可直接比較：{'是' if comparable else '否（不可直接比較：單位或活動單位不同，不算百分比）'}",
        f"- 受影響結果筆數（`n_affected_records`）：{n_affected_records}",
        "- 百分比變動公式：`pct_diff = (new - old) / old`（**分母為 old**；old = 0 時標示「不可計算」）",
        "",
        "## 係數差異（依氣體）",
        "",
        "| 氣體 | old 值 | new 值 | old 單位 | new 單位 | old 活動單位 | new 活動單位 | old 狀態 | new 狀態 | 百分比差異（分母為 old） |",
        "|---|---:|---:|---|---|---|---|---|---|---:|",
    ]
    for fr in factor_rows:
        md.append(
            f"| {fr['gas']} | {fr['old_ef_value'] or '（空白）'} | {fr['new_ef_value'] or '（空白）'} | "
            f"{fr['old_ef_unit']} | {fr['new_ef_unit']} | {fr['old_activity_unit']} | {fr['new_activity_unit']} | "
            f"{fr['old_status']} | {fr['new_status']} | {fr['pct_diff']} |"
        )

    md += [
        "",
        "## 排放影響（kgCO2e，分母為 old）",
        "",
        "| scope | old_kg | new_kg | diff_kg | pct_diff（(new-old)/old，分母為 old） |",
        "|---|---:|---:|---:|---:|",
    ]
    for sr in scope_rows:
        md.append(
            f"| {sr['scope']} | {sr['old_kg']} | {sr['new_kg']} | {sr['diff_kg']} | {sr['pct_diff']} |"
        )
    md += ["", f"說明：{DISCLAIMER}"]
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    return {
        "factor_id": factor_id,
        "old_version": old_version,
        "new_version": new_version,
        "comparable": comparable,
        "n_affected_records": n_affected_records,
        "factor_rows": factor_rows,
        "scope_rows": scope_rows,
        "csv_path": csv_path,
        "md_path": md_path,
    }


def main():
    ap = argparse.ArgumentParser(description="係數版本比較與排放影響分析")
    ap.add_argument("--raw", required=True, help="原始活動量 CSV 路徑")
    ap.add_argument("--config-dir", default=str(CONFIG_DIR), help="係數與排放源設定目錄")
    ap.add_argument("--factor", required=True, help="要比較的 factor_id")
    ap.add_argument("--old", required=True, help="舊版本名稱（作為百分比分母）")
    ap.add_argument("--new", required=True, help="新版本名稱")
    ap.add_argument("--out", required=True, help="輸出目錄（子執行結果寫入 _compare/，不覆蓋主報表）")
    ap.add_argument("--sites", default=None, help="據點主檔 CSV 路徑")
    ap.add_argument("--review", default=None, help="人工覆核決策 CSV 路徑")
    ap.add_argument("--heating-values", default=None, help="覆寫熱值 CSV（僅供測試）")
    ap.add_argument("--year", type=int, default=INVENTORY_YEAR, help="盤查年度（預設 2025）")
    args = ap.parse_args()

    res = compare(
        raw_path=args.raw,
        factor_id=args.factor,
        old_version=args.old,
        new_version=args.new,
        out_dir=args.out,
        config_dir=args.config_dir,
        sites_path=args.sites,
        review_path=args.review,
        heating_values_path=args.heating_values,
        year=args.year,
    )
    print(f"[COMPARE] factor={args.factor} old={args.old} new={args.new} "
          f"comparable={res['comparable']} affected={res['n_affected_records']} "
          f"csv={res['csv_path']}")


if __name__ == "__main__":
    main()

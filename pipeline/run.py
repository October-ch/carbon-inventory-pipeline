"""管線主入口：串接 ingest → normalize → validate → review → calculate → export → evaluate。

執行方式：
    python -m pipeline.run --raw data/sim_raw/activity_raw.csv --db reports/pipeline.db --out reports/

可選參數：
    --sites            據點與別名 CSV（預設為與 --raw 同目錄的 sites.csv）
    --key              注入錯誤答案表（預設為與 --raw 同目錄的 injected_errors_key.csv；
                       若檔案不存在則略過 evaluate，檢核／覆核邏輯完全不讀取此檔）
    --config-dir       係數與排放源設定目錄（預設為 config/）
    --review           人工覆核決策 CSV（預設為 <config-dir>/review_decisions.csv）
    --factor-version   覆寫單一係數版本，格式 FACTOR_ID=VERSION（可重複指定）
    --heating-values   覆寫熱值檔路徑（僅供單元／整合測試使用）
    --year             盤查年度（預設 2025）
"""
import argparse
import subprocess
import time
from pathlib import Path

from . import calculate, db, evaluate, excel_recon, export, factors, ingest, normalize, review, validate
from .config import CONFIG_DIR, INVENTORY_YEAR, ROOT


def _git_commit():
    """取得目前 git 短 commit hash（失敗時回傳 'unknown'）。"""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip() or "unknown"
    except Exception:
        return "unknown"


def _parse_factor_overrides(items) -> dict[str, str]:
    overrides = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--factor-version 格式錯誤：「{item}」，應為 FACTOR_ID=VERSION")
        fid, ver = item.split("=", 1)
        fid = fid.strip()
        ver = ver.strip()
        if not fid:
            raise ValueError(f"--factor-version 缺少 FACTOR_ID：「{item}」")
        overrides[fid] = ver
    return overrides


def run_pipeline(raw_path, db_path, out_dir, sites_path=None, key_path=None,
                 config_dir=CONFIG_DIR, heating_values_path=None, year=INVENTORY_YEAR,
                 review_path=None, factor_overrides: dict[str, str] | None = None,
                 emission_factors_path=None):
    """執行完整碳盤查資料管線，回傳執行摘要 dict。"""
    t0 = time.perf_counter()
    raw_path = Path(raw_path)
    out_dir = Path(out_dir)
    config_dir = Path(config_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    sites_path = Path(sites_path) if sites_path else raw_path.parent / "sites.csv"
    if key_path is None:
        candidate = raw_path.parent / "injected_errors_key.csv"
        key_path = candidate if candidate.exists() else None
    else:
        key_path = Path(key_path)

    effective_review_path = Path(review_path) if review_path is not None else (config_dir / "review_decisions.csv")
    decisions = review.load_decisions(effective_review_path)

    input_sha = ingest.file_sha256(raw_path)
    run_id = f"run-{input_sha[:12]}"

    conn = db.connect(db_path, fresh=True)
    try:
        # 1. 建立 schema 與 views
        db.run_script(conn, "schema.sql")
        db.run_script(conn, "views.sql")

        # 2. ingest（原始資料原樣載入）與載入設定／選用係數版本
        n_rows_raw = ingest.load_raw(conn, raw_path)
        ingest.load_sites(conn, sites_path)
        fuel_map = factors.load_config(
            conn,
            config_dir=config_dir,
            heating_values_path=heating_values_path,
            emission_factors_path=emission_factors_path,
            factor_overrides=factor_overrides,
        )

        # 3. normalize（據點別名、日期格式、單位換算）
        normalize.normalize_all(conn)

        # 4. validate（R-DUP、R-MISSING、R-NEG、R-MAG、R-MONTH）
        #    注意：validate 與 review 階段絕不讀取 injected_errors_key.csv
        rule_counts = {}
        for rule_id, fn in validate.RULES:
            rule_counts[rule_id] = fn(conn, year=year) if rule_id == "R-MONTH" else fn(conn)

        # 5. review（人工覆核決策：不修改 activity_raw，修正／恢復後不重跑 R-MAG）
        review_summary = review.apply_decisions(conn, decisions)

        # 6. calculate（Python Decimal 計算，寫入 inventory_result）
        results, n_missing_factor = calculate.calculate_all(conn, fuel_map)
        py_totals = calculate.python_totals_by_scope(results)

        # 7. 寫入 run_metadata 與本次選用係數快照 run_factor_snapshot
        n_ok = conn.execute("SELECT COUNT(*) FROM activity_clean WHERE status = 'ok'").fetchone()[0]
        n_excluded = conn.execute("SELECT COUNT(*) FROM activity_clean WHERE status = 'excluded'").fetchone()[0]
        status = "incomplete" if n_missing_factor > 0 else "complete"
        meta = {
            "run_id": run_id,
            "started_at": db.now_iso(),
            "git_commit": _git_commit(),
            "input_sha256": input_sha,
            "status": status,
            "n_rows_raw": n_rows_raw,
            "n_ok": n_ok,
            "n_excluded": n_excluded,
            "n_missing_factor": n_missing_factor,
        }
        conn.execute(
            "INSERT INTO run_metadata (run_id, started_at, git_commit, input_sha256, status, "
            "n_rows_raw, n_ok, n_excluded, n_missing_factor) VALUES (?,?,?,?,?,?,?,?,?)",
            (meta["run_id"], meta["started_at"], meta["git_commit"], meta["input_sha256"],
             meta["status"], meta["n_rows_raw"], meta["n_ok"], meta["n_excluded"], meta["n_missing_factor"]),
        )
        factors.record_factor_snapshot(conn, run_id)
        conn.commit()

        # 8. evaluate（只在檢核、覆核與計算全部完成後才讀取答案表）
        eval_result = None
        if key_path and key_path.exists():
            eval_result = evaluate.evaluate(conn, key_path)
            evaluate.write_reports(eval_result, out_dir)

        # 9. export（報表、對帳、Excel 獨立對帳、標準底稿、覆核紀錄、係數快照、執行摘要）
        export.write_inventory_summary(conn, out_dir)
        export.write_validation_log(conn, out_dir)
        recon_rows = export.write_reconciliation(conn, py_totals, out_dir)
        wrows = export.worksheet_rows(conn, results)
        aligned = export.write_standard_worksheet(conn, results, out_dir, rows=wrows)
        excel_recon_path = excel_recon.write_reconciliation_workbook(
            wrows, py_totals, out_dir / "reconciliation_workbook.xlsx"
        )
        excel_counts = excel_recon.count_recalculable(wrows)
        export.write_review_decisions(conn, out_dir)
        export.write_factor_snapshot(conn, out_dir)
        export.write_run_summary(
            conn, meta, recon_rows, eval_result, out_dir,
            review_summary=review_summary, excel_recon_counts=excel_counts,
        )
    finally:
        conn.close()

    elapsed = time.perf_counter() - t0
    return {
        "meta": meta,
        "rule_counts": rule_counts,
        "review_summary": review_summary,
        "n_result_rows": len(results),
        "py_totals": py_totals,
        "recon_rows": recon_rows,
        "eval_result": eval_result,
        "worksheet_aligned": aligned,
        "excel_recon_path": excel_recon_path,
        "elapsed_sec": elapsed,
    }


def main():
    ap = argparse.ArgumentParser(description="碳盤查資料管線（SQL × Python 資料驗證）")
    ap.add_argument("--raw", required=True, help="原始活動量 CSV 路徑")
    ap.add_argument("--db", required=True, help="輸出 SQLite 資料庫路徑")
    ap.add_argument("--out", required=True, help="輸出報表目錄")
    ap.add_argument("--sites", default=None, help="據點主檔與別名 CSV 路徑（預設與 --raw 同目錄）")
    ap.add_argument("--key", default=None, help="注入錯誤答案表（僅供 evaluate 使用）")
    ap.add_argument("--config-dir", default=str(CONFIG_DIR), help="係數與排放源設定目錄")
    ap.add_argument("--review", default=None, help="人工覆核決策 CSV 路徑（預設 <config-dir>/review_decisions.csv）")
    ap.add_argument("--factor-version", action="append", default=[], metavar="FACTOR_ID=VERSION",
                    help="覆寫指定係數版本（可重複指定）")
    ap.add_argument("--heating-values", default=None, help="覆寫低位熱值 CSV（僅供測試）")
    ap.add_argument("--year", type=int, default=INVENTORY_YEAR, help="盤查年度（預設 2025）")
    args = ap.parse_args()

    overrides = _parse_factor_overrides(args.factor_version)
    summary = run_pipeline(
        raw_path=args.raw,
        db_path=args.db,
        out_dir=args.out,
        sites_path=args.sites,
        key_path=args.key,
        config_dir=args.config_dir,
        heating_values_path=args.heating_values,
        year=args.year,
        review_path=args.review,
        factor_overrides=overrides or None,
    )
    m = summary["meta"]
    print(f"[DONE] run_id={m['run_id']} status={m['status']} "
          f"raw={m['n_rows_raw']} ok={m['n_ok']} excluded={m['n_excluded']} "
          f"missing_factor={m['n_missing_factor']} results={summary['n_result_rows']} "
          f"elapsed={summary['elapsed_sec']:.2f}s")


if __name__ == "__main__":
    main()

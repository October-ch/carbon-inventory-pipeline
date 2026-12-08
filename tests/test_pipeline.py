"""整合與驗收測試（對應任務規格 A2～A10）。"""
import csv
import hashlib
import shutil
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from pipeline import run as pipeline_run
from pipeline.config import CONFIG_DIR, ROOT, read_csv, to_decimal

RAW_DIR = ROOT / "data" / "sim_raw"
RAW_CSV = RAW_DIR / "activity_raw.csv"
KEY_CSV = RAW_DIR / "injected_errors_key.csv"
SITES_CSV = RAW_DIR / "sites.csv"
GEN_SCRIPT = RAW_DIR / "generate_raw_data.py"
TEST_HV = ROOT / "tests" / "fixtures" / "heating_values_TEST_ONLY.csv"


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _run(tmp_path, name="run1", raw=RAW_CSV, sites=SITES_CSV, key=KEY_CSV, hv=None):
    out = tmp_path / name
    db_path = out / "pipeline.db"
    summary = pipeline_run.run_pipeline(
        raw_path=raw, db_path=db_path, out_dir=out,
        sites_path=sites, key_path=key, heating_values_path=hv,
    )
    return db_path, out, summary


# ------------------------------------------------------------------
# A2: 所有資料表與 views 存在且欄位符合第 4 節
# ------------------------------------------------------------------
def test_a2_schema_tables_and_views(tmp_path):
    db_path, _, _ = _run(tmp_path)
    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    views = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")}

    expected_tables = {
        "sites", "site_alias", "activity_raw", "activity_clean", "validation_log",
        "emission_sources", "emission_factors", "heating_values", "gwp",
        "inventory_result", "run_metadata",
    }
    expected_views = {
        "v_activity_ok", "v_monthly_by_site", "v_inventory_by_scope", "v_validation_summary",
    }
    assert expected_tables.issubset(tables)
    assert expected_views.issubset(views)

    # 檢查關鍵欄位存在
    raw_cols = {r[1] for r in conn.execute("PRAGMA table_info(activity_raw)")}
    assert {"record_id", "site_name", "period", "category", "item", "quantity",
            "unit", "voucher_no", "remark", "source_file", "loaded_at"}.issubset(raw_cols)
    res_cols = {r[1] for r in conn.execute("PRAGMA table_info(inventory_result)")}
    assert {"result_id", "record_id", "site_code", "period_month", "scope", "category",
            "item", "gas", "activity_qty_std", "factor_id", "factor_version",
            "co2e_kg", "calc_note"}.issubset(res_cols)
    conn.close()


# ------------------------------------------------------------------
# A3: 原始資料不可變（筆數與逐列內容完全相同）
# ------------------------------------------------------------------
def test_a3_raw_data_immutable(tmp_path):
    db_path, _, _ = _run(tmp_path)
    csv_rows = read_csv(RAW_CSV)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    db_rows = [dict(r) for r in conn.execute("SELECT * FROM activity_raw ORDER BY rowid")]
    conn.close()

    assert len(db_rows) == len(csv_rows)
    cols = ["record_id", "site_name", "period", "category", "item", "quantity", "unit", "voucher_no", "remark"]
    for csv_r, db_r in zip(csv_rows, db_rows):
        for c in cols:
            assert db_r[c] == csv_r[c], f"record {csv_r['record_id']} 欄位 {c} 不一致"


# ------------------------------------------------------------------
# A4: 偵測率門檻與 false positive <= 5%
# ------------------------------------------------------------------
def _assert_a4_thresholds(eval_res):
    must_100 = [
        "duplicate", "missing_value", "negative_value", "date_format",
        "site_name_variant", "unit_mwh_convertible", "outlier",
        "unit_magnitude_suspect", "missing_month（可偵測者）",
    ]
    for k in must_100:
        rate = eval_res["rates"].get(k)
        if rate is not None:
            assert rate == Decimal(1), f"{k} 偵測率為 {rate}，未達 100%"
    assert eval_res["fp_rate"] <= Decimal("0.05"), f"FP 率 {eval_res['fp_rate']} 超過 5%"


def test_a4_detection_rates(tmp_path):
    _, _, summary = _run(tmp_path)
    _assert_a4_thresholds(summary["eval_result"])
    assert summary["eval_result"]["fp_count"] == 0


# ------------------------------------------------------------------
# A5: 答案表隔離（移走 injected_errors_key.csv，檢核結果完全不變）
# ------------------------------------------------------------------
def test_a5_key_isolation(tmp_path):
    # 執行 1：有答案表
    db1, _, _ = _run(tmp_path, "with_key")

    # 執行 2：把 raw 與 sites 複製到沒有 injected_errors_key.csv 的目錄
    isolated = tmp_path / "isolated_input"
    isolated.mkdir()
    shutil.copy(RAW_CSV, isolated / "activity_raw.csv")
    shutil.copy(SITES_CSV, isolated / "sites.csv")
    assert not (isolated / "injected_errors_key.csv").exists()

    db2, _, summary2 = _run(tmp_path, "without_key",
                            raw=isolated / "activity_raw.csv",
                            sites=isolated / "sites.csv",
                            key=None)
    assert summary2["eval_result"] is None

    def _dump(db_path):
        conn = sqlite3.connect(db_path)
        clean = conn.execute("SELECT * FROM activity_clean ORDER BY record_id").fetchall()
        logs = conn.execute(
            "SELECT record_id, rule_id, error_type, severity, action, detail FROM validation_log ORDER BY log_id"
        ).fetchall()
        res = conn.execute("SELECT * FROM inventory_result ORDER BY result_id").fetchall()
        conn.close()
        return clean, logs, res

    assert _dump(db1) == _dump(db2)


# ------------------------------------------------------------------
# A6: 獨立對帳（純 Python Decimal 逐筆重算，與 inventory_result & SQL 合計比對 < 1e-6）
# ------------------------------------------------------------------
def test_a6_independent_reconciliation(tmp_path):
    db_path, out, summary = _run(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # 純 Python 從 activity_clean + config 獨立重算（不經 SQL 彙總）
    sources = {(r["site_code"], r["category"], r["item"]): r
               for r in read_csv(CONFIG_DIR / "emission_sources.csv")}
    ef_map = {(r["factor_id"], r["gas"]): to_decimal(r["ef_value"])
              for r in read_csv(CONFIG_DIR / "emission_factors.csv")}

    independent_by_scope = {}
    for r in conn.execute("SELECT * FROM activity_clean WHERE status='ok' ORDER BY record_id"):
        src = sources[(r["site_code"], r["category"], r["item"])]
        scope = int(src["scope"])
        ef = ef_map[(src["factor_id"], "CO2e")]
        co2e = to_decimal(r["quantity_std"]) * ef
        independent_by_scope[scope] = independent_by_scope.get(scope, Decimal(0)) + co2e

    # 比對 SQL v_inventory_by_scope 與獨立計算
    sql_by_scope = {r["scope"]: to_decimal(r["co2e_kg"])
                    for r in conn.execute("SELECT scope, co2e_kg FROM v_inventory_by_scope")}
    conn.close()

    assert set(independent_by_scope) == set(sql_by_scope)
    for scope in independent_by_scope:
        assert abs(independent_by_scope[scope] - sql_by_scope[scope]) < Decimal("1e-6")

    # 檢查 reconciliation.csv 全 PASS
    recon = read_csv(out / "reconciliation.csv")
    assert all(r["within_1e-6"] == "PASS" for r in recon)


# ------------------------------------------------------------------
# A7: 排除不入帳
# ------------------------------------------------------------------
def test_a7_excluded_never_in_inventory_result(tmp_path):
    db_path, _, _ = _run(tmp_path)
    conn = sqlite3.connect(db_path)
    excluded_ids = {r[0] for r in conn.execute("SELECT record_id FROM activity_clean WHERE status='excluded'")}
    result_ids = {r[0] for r in conn.execute("SELECT DISTINCT record_id FROM inventory_result")}
    conn.close()

    assert len(excluded_ids) > 0
    assert excluded_ids.isdisjoint(result_ids)


# ------------------------------------------------------------------
# A8: 缺係數處理 + TEST_ONLY 假熱值驗證燃料公式且不污染 config / reports
# ------------------------------------------------------------------
def test_a8_missing_factor_and_fuel_test_only_fixture(tmp_path):
    # 1. 預設執行（熱值空白、飛機係數空白）→ incomplete，燃料與飛機記 factor_missing
    db_path, _, summary = _run(tmp_path, "default")
    assert summary["meta"]["status"] == "incomplete"
    assert summary["meta"]["n_missing_factor"] > 0

    conn = sqlite3.connect(db_path)
    missing_items = {r[0] for r in conn.execute(
        "SELECT DISTINCT c.item FROM activity_clean c WHERE c.exclude_reason='factor_missing'")}
    conn.close()
    assert {"汽油", "柴油", "飛機"}.issubset(missing_items)

    # 2. 使用 TEST_ONLY 假熱值 → 燃料應產出 CO2 / CH4 / N2O 三列，飛機仍缺係數
    db_hv, _, summary_hv = _run(tmp_path, "with_test_hv", hv=TEST_HV)
    conn = sqlite3.connect(db_hv)
    fuel_gases = {r[0] for r in conn.execute(
        "SELECT DISTINCT gas FROM inventory_result WHERE category='燃料'")}
    fuel_rows = conn.execute("SELECT COUNT(*) FROM inventory_result WHERE category='燃料'").fetchone()[0]
    conn.close()
    assert fuel_gases == {"CO2", "CH4", "N2O"}
    assert fuel_rows > 0 and fuel_rows % 3 == 0
    assert summary_hv["meta"]["status"] == "incomplete"  # 飛機仍無係數

    # 3. 確認 TEST_ONLY 字串沒有出現在 config/ 或 reports/
    for p in list(CONFIG_DIR.glob("*.csv")) + list((ROOT / "reports").glob("*.csv")) + list((ROOT / "reports").glob("*.md")):
        assert "TEST_ONLY" not in p.read_text(encoding="utf-8-sig"), f"{p} 出現測試假值"


# ------------------------------------------------------------------
# A9: 換種子重測 + generate_raw_data.py 預設輸出 sha256 不變
# ------------------------------------------------------------------
def test_a9_generator_default_sha256_and_multi_seed(tmp_path):
    # 預設（seed=2025）與既有 data/sim_raw/ 一致
    default_out = tmp_path / "seed_default"
    subprocess.run([sys.executable, str(GEN_SCRIPT), "--outdir", str(default_out)], check=True)
    for fname in ("activity_raw.csv", "sites.csv", "injected_errors_key.csv"):
        assert _sha256(default_out / fname) == _sha256(RAW_DIR / fname)

    # 至少 2 個不同種子（7、9、42；其中 9 會抽到冷媒 event 型缺月）重新產生資料並跑完整管線，A4 門檻仍成立
    for seed in (7, 9, 42):
        s_dir = tmp_path / f"seed_{seed}"
        subprocess.run([sys.executable, str(GEN_SCRIPT), "--seed", str(seed), "--outdir", str(s_dir)], check=True)
        _, _, summary = _run(
            tmp_path, f"run_seed_{seed}",
            raw=s_dir / "activity_raw.csv",
            sites=s_dir / "sites.csv",
            key=s_dir / "injected_errors_key.csv",
        )
        _assert_a4_thresholds(summary["eval_result"])


# ------------------------------------------------------------------
# A10: 冪等（連跑兩次，inventory_result 與所有報表 hash 相同）
# ------------------------------------------------------------------
def test_a10_idempotency(tmp_path):
    db1, out1, _ = _run(tmp_path, "run_a")
    db2, out2, _ = _run(tmp_path, "run_b")

    def _result_rows(db_path):
        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT * FROM inventory_result ORDER BY result_id").fetchall()
        conn.close()
        return rows

    assert _result_rows(db1) == _result_rows(db2)

    report_files = [
        "inventory_summary.csv", "inventory_summary.md", "validation_log.csv",
        "detection_report.csv", "detection_report.md", "reconciliation.csv",
        "standard_worksheet.csv", "run_summary.md",
        "review_decisions.csv", "factor_snapshot.csv",
    ]
    for fname in report_files:
        assert _sha256(out1 / fname) == _sha256(out2 / fname), f"{fname} 兩次執行 hash 不同"

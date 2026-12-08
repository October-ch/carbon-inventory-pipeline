"""v0.1 收尾功能測試（對應 SPEC §2～§5 與 §8 AC1～AC3）。

涵蓋：
1. pipeline_bridge 與 inventory 串接（含空工作表安全處理、Decimal 總量相等、錯誤契約）
2. Excel 獨立對帳（公式檢查、明細 Decimal 重算 < 1e-6、多氣體燃料標記、固定 properties、儲存格冪等）
3. 人工覆核 review（三種決策效果、MWh 單位換算、各種拒絕情境、raw 不可變、H-REVIEW 不計入 FP、格式驗證、冪等）
4. 係數版本管理與影響比較（0/>1 active ValueError、未知版本 ValueError、override 計算與保留舊版、compare 分母與不可直接比較、主報表不覆蓋）
"""
import ast
import hashlib
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook

import inventory
import pipeline_bridge
from pipeline import compare_factors, db, factors, normalize, review, run as pipeline_run, validate
from pipeline.config import CONFIG_DIR, ROOT, read_csv, to_decimal, write_csv
from pipeline.review import DECISION_COLUMNS

RAW_DIR = ROOT / "data" / "sim_raw"
RAW_CSV = RAW_DIR / "activity_raw.csv"
SITES_CSV = RAW_DIR / "sites.csv"
KEY_CSV = RAW_DIR / "injected_errors_key.csv"
TEST_HV = ROOT / "tests" / "fixtures" / "heating_values_TEST_ONLY.csv"
TEST_EF_VERSIONS = ROOT / "tests" / "fixtures" / "emission_factors_versions_TEST_ONLY.csv"


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _copy_config_with_ef(tmp_path, ef_source=TEST_EF_VERSIONS):
    cfg = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, cfg)
    shutil.copy(ef_source, cfg / "emission_factors.csv")
    return cfg


# ==================================================================
# 1. 全域不變量 I6 與新輸出存在（AC2）
# ==================================================================
def test_default_scope_totals_and_new_outputs(tmp_path):
    out = tmp_path / "default_out"
    db_path = out / "pipeline.db"
    summary = pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=db_path, out_dir=out)

    py_totals = summary["py_totals"]
    assert py_totals[1] == Decimal("25197.85")
    assert py_totals[2] == Decimal("954753.9412")
    assert py_totals[3] == Decimal("376.839")

    for fname in ("reconciliation_workbook.xlsx", "review_decisions.csv", "factor_snapshot.csv"):
        assert (out / fname).exists(), f"缺少新輸出檔案：{fname}"

    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"review_decision", "factor_selection", "run_factor_snapshot"}.issubset(tables)


# ==================================================================
# 2. Bridge 串接與 inventory 相容（§2）
# ==================================================================
def test_bridge_does_not_import_streamlit():
    tree = ast.parse((ROOT / "app" / "pipeline_bridge.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "streamlit" not in imported


def test_bridge_load_worksheet_rows_and_payload_exact_total(tmp_path):
    out = tmp_path / "bridge_out"
    res = pipeline_bridge.run_and_load(raw_path=RAW_CSV, out_dir=out)

    rows = res["rows"]
    assert len(rows) == 60
    assert all(set(r.keys()) == set(inventory.FIELDS) for r in rows)
    assert all(isinstance(v, str) for r in rows for v in r.values())

    # 驗證通過 inventory.validate_rows 且支援 zh-TW / en payload（燃料底稿 0 筆時不崩潰）
    inventory.validate_rows(rows)
    payload_zh = inventory.build_payload(rows, language="zh-TW")
    payload_en = inventory.build_payload(rows, language="en")
    assert "燃料" in payload_zh["report"]
    assert "Fuel" in payload_en["report"]

    # build_payload 的未四捨五入 total 等於管線 total / 1000（Decimal 精確相等）
    recon_total_row = next(r for r in res["recon_rows"] if r["scope"] == "total")
    pipeline_total_kg = Decimal("25197.85") + Decimal("954753.9412") + Decimal("376.839")
    assert Decimal(recon_total_row["python_decimal_kg"]) == pipeline_total_kg
    assert Decimal(payload_zh["metrics"]["total"]["raw_value"]) == pipeline_total_kg / Decimal(1000)

    # inventory.load_rows(path) 與預設 load_rows() 相容
    assert len(inventory.load_rows()) == 34
    assert inventory.load_rows(res["worksheet_path"]) == rows


def test_bridge_error_contracts(tmp_path):
    with pytest.raises(FileNotFoundError):
        pipeline_bridge.load_worksheet_rows(tmp_path / "not_exist.csv")

    bad_csv = tmp_path / "bad_worksheet.csv"
    write_csv(bad_csv, ["row_id", "sheet", "activity"], [{"row_id": "R1", "sheet": "用電底稿", "activity": "10"}])
    with pytest.raises(ValueError) as exc_info:
        pipeline_bridge.load_worksheet_rows(bad_csv)
    assert "factor" in str(exc_info.value)
    assert "month" in str(exc_info.value)


# ==================================================================
# 3. Excel 獨立對帳（§3）
# ==================================================================
def test_excel_reconciliation_formulas_decimal_sum_and_properties(tmp_path):
    out1 = tmp_path / "excel_run1"
    out2 = tmp_path / "excel_run2"
    s1 = pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=out1 / "pipeline.db", out_dir=out1)
    pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=out2 / "pipeline.db", out_dir=out2)

    wb1 = load_workbook(out1 / "reconciliation_workbook.xlsx", data_only=False)
    wb2 = load_workbook(out2 / "reconciliation_workbook.xlsx", data_only=False)

    assert wb1.sheetnames == ["明細", "對帳", "說明"]
    assert wb1.properties.created == datetime(2025, 1, 1, 0, 0, 0)
    assert wb1.properties.modified == datetime(2025, 1, 1, 0, 0, 0)

    # 兩次執行所有工作表儲存格內容完全一致（I4）
    for sname in wb1.sheetnames:
        cells1 = list(wb1[sname].iter_rows(values_only=True))
        cells2 = list(wb2[sname].iter_rows(values_only=True))
        assert cells1 == cells2, f"工作表 {sname} 兩次執行儲存格內容不同"

    ws_detail = wb1["明細"]
    headers = [c.value for c in ws_detail[1]]
    assert headers == [
        "row_id", "scope", "item", "activity", "factor",
        "unit", "factor_unit", "excel_co2e_kg", "pipeline_co2e_kg", "可獨立重算",
    ]

    recalc_by_scope = {}
    for r_idx in range(2, ws_detail.max_row + 1):
        sc = ws_detail.cell(r_idx, 2).value
        act = ws_detail.cell(r_idx, 4).value
        fac = ws_detail.cell(r_idx, 5).value
        formula = ws_detail.cell(r_idx, 8).value
        indep = ws_detail.cell(r_idx, 10).value
        assert isinstance(sc, int)
        assert formula == f"=D{r_idx}*E{r_idx}"
        assert indep == "Y"
        recalc_by_scope[sc] = recalc_by_scope.get(sc, Decimal(0)) + to_decimal(act) * to_decimal(fac)

    for sc, py_val in s1["py_totals"].items():
        assert abs(recalc_by_scope[sc] - py_val) < Decimal("1e-6")

    ws_recon = wb1["對帳"]
    for sr, expected_scope in enumerate([1, 2, 3, "total"], start=2):
        assert ws_recon.cell(sr, 1).value == expected_scope
        assert str(ws_recon.cell(sr, 2).value).startswith("=SUMIF(明細!")
        assert ws_recon.cell(sr, 4).value == f"=B{sr}-C{sr}"
        assert ws_recon.cell(sr, 5).value == f'=IF(ABS(D{sr})<0.000001,"PASS","FAIL")'


def test_excel_reconciliation_marks_multi_gas_fuel_rows(tmp_path):
    out = tmp_path / "excel_fuel"
    pipeline_run.run_pipeline(
        raw_path=RAW_CSV, db_path=out / "pipeline.db", out_dir=out, heating_values_path=TEST_HV
    )
    wb = load_workbook(out / "reconciliation_workbook.xlsx", data_only=False)
    ws_detail = wb["明細"]
    non_indep = [
        ws_detail.cell(r, 1).value
        for r in range(2, ws_detail.max_row + 1)
        if ws_detail.cell(r, 10).value == "N"
    ]
    assert len(non_indep) > 0
    summary_md = (out / "run_summary.md").read_text(encoding="utf-8")
    assert f"多氣體燃料列無法以單一乘式重算 {len(non_indep)} 筆" in summary_md


# ==================================================================
# 4. 人工覆核（§4）
# ==================================================================
def test_load_decisions_missing_empty_and_example(tmp_path):
    assert review.load_decisions(tmp_path / "missing.csv") == []
    assert review.load_decisions(CONFIG_DIR / "review_decisions.csv") == []
    ex = review.load_decisions(CONFIG_DIR / "review_decisions.example.csv")
    assert len(ex) == 3
    assert all("示範用" in d["reason"] for d in ex)


@pytest.mark.parametrize("rows,bad_id_hint", [
    # 非法 decision
    ([{"decision_id": "D-BAD-DEC", "record_id": "R0001", "error_type": "negative_value",
       "decision": "delete", "corrected_quantity": "", "corrected_unit": "",
       "reason": "理由", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-BAD-DEC"),
    # 缺 reason
    ([{"decision_id": "D-NO-REASON", "record_id": "R0001", "error_type": "negative_value",
       "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
       "reason": "   ", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-NO-REASON"),
    # 缺 reviewer
    ([{"decision_id": "D-NO-REV", "record_id": "R0001", "error_type": "negative_value",
       "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
       "reason": "理由", "reviewer": "", "decided_at": "2025-12-11"}], "D-NO-REV"),
    # 缺 decided_at
    ([{"decision_id": "D-NO-DATE", "record_id": "R0001", "error_type": "negative_value",
       "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
       "reason": "理由", "reviewer": "王小明", "decided_at": ""}], "D-NO-DATE"),
    # correct 缺值
    ([{"decision_id": "D-CORR-EMPTY", "record_id": "R0001", "error_type": "negative_value",
       "decision": "correct", "corrected_quantity": "", "corrected_unit": "",
       "reason": "理由", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-CORR-EMPTY"),
    # correct 非數字
    ([{"decision_id": "D-CORR-NAN", "record_id": "R0001", "error_type": "negative_value",
       "decision": "correct", "corrected_quantity": "abc", "corrected_unit": "",
       "reason": "理由", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-CORR-NAN"),
    # correct 無限大
    ([{"decision_id": "D-CORR-INF", "record_id": "R0001", "error_type": "negative_value",
       "decision": "correct", "corrected_quantity": "Infinity", "corrected_unit": "",
       "reason": "理由", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-CORR-INF"),
    # correct 負數
    ([{"decision_id": "D-CORR-NEG", "record_id": "R0001", "error_type": "negative_value",
       "decision": "correct", "corrected_quantity": "-1", "corrected_unit": "",
       "reason": "理由", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-CORR-NEG"),
    # decision_id 重複
    ([{"decision_id": "D-DUP", "record_id": "R0001", "error_type": "negative_value",
       "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
       "reason": "理由1", "reviewer": "王小明", "decided_at": "2025-12-11"},
      {"decision_id": "D-DUP", "record_id": "R0115", "error_type": "duplicate",
       "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
       "reason": "理由2", "reviewer": "王小明", "decided_at": "2025-12-11"}], "D-DUP"),
])
def test_load_decisions_format_errors(tmp_path, rows, bad_id_hint):
    p = tmp_path / "bad_review.csv"
    write_csv(p, DECISION_COLUMNS, rows)
    with pytest.raises(ValueError) as exc_info:
        review.load_decisions(p)
    assert bad_id_hint in str(exc_info.value)


def test_load_decisions_missing_header_column(tmp_path):
    p = tmp_path / "missing_col.csv"
    write_csv(p, ["decision_id", "record_id"], [{"decision_id": "D1", "record_id": "R0001"}])
    with pytest.raises(ValueError) as exc_info:
        review.load_decisions(p)
    assert "decision_id" in str(exc_info.value)


def test_review_decisions_apply_reject_raw_immutable_and_idempotent(tmp_path):
    rev_csv = tmp_path / "decisions.csv"
    decisions_data = [
        # 1. accept_exclusion（duplicate）
        {"decision_id": "D01", "record_id": "R0115", "error_type": "duplicate",
         "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
         "reason": "確認重複登錄", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 2. correct（MWh → kWh 換算）
        {"decision_id": "D02", "record_id": "R0013", "error_type": "unit_magnitude_suspect",
         "decision": "correct", "corrected_quantity": "32.296", "corrected_unit": "MWh",
         "reason": "原始帳單單位為 MWh", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 3. correct（沿用 unit_std）
        {"decision_id": "D03", "record_id": "R0001", "error_type": "negative_value",
         "decision": "correct", "corrected_quantity": "21487.7", "corrected_unit": "",
         "reason": "誤植負號更正", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 4. reinstate（unit_magnitude_suspect 確認停工低用電，且不重跑 R-MAG）
        {"decision_id": "D04", "record_id": "R0027", "error_type": "unit_magnitude_suspect",
         "decision": "reinstate", "corrected_quantity": "", "corrected_unit": "",
         "reason": "確認歲修低用電屬實", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 5. 拒絕：duplicate 不可 correct
        {"decision_id": "D05", "record_id": "R0116", "error_type": "duplicate",
         "decision": "correct", "corrected_quantity": "1000", "corrected_unit": "",
         "reason": "嘗試修正重複列", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 6. 拒絕：非 excluded 正常紀錄
        {"decision_id": "D06", "record_id": "R0002", "error_type": "negative_value",
         "decision": "correct", "corrected_quantity": "100", "corrected_unit": "",
         "reason": "嘗試改正常列", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 7. 拒絕：error_type 不符（R0062 實際是 missing_value）
        {"decision_id": "D07", "record_id": "R0062", "error_type": "outlier",
         "decision": "correct", "corrected_quantity": "300", "corrected_unit": "",
         "reason": "錯誤類型填錯", "reviewer": "林稽核", "decided_at": "2025-12-11"},
        # 8. 拒絕：missing_value 不可 reinstate
        {"decision_id": "D08", "record_id": "R0062", "error_type": "missing_value",
         "decision": "reinstate", "corrected_quantity": "", "corrected_unit": "",
         "reason": "空白不可直接恢復", "reviewer": "林稽核", "decided_at": "2025-12-11"},
    ]
    write_csv(rev_csv, DECISION_COLUMNS, decisions_data)

    out1 = tmp_path / "rev_run1"
    out2 = tmp_path / "rev_run2"
    s1 = pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=out1 / "pipeline.db", out_dir=out1, review_path=rev_csv)
    pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=out2 / "pipeline.db", out_dir=out2, review_path=rev_csv)

    assert s1["review_summary"] == {
        "applied": 4,
        "rejected": 4,
        "by_decision": {"accept_exclusion": 1, "correct": 2, "reinstate": 1},
    }
    # H-REVIEW 不計入 false positive，偵測率仍維持 0 FP
    assert s1["eval_result"]["fp_count"] == 0

    # 冪等檢查
    for fname in ("review_decisions.csv", "validation_log.csv", "run_summary.md", "standard_worksheet.csv"):
        assert _sha256(out1 / fname) == _sha256(out2 / fname)

    conn = sqlite3.connect(out1 / "pipeline.db")
    conn.row_factory = sqlite3.Row
    # activity_raw 完全不變（I2）
    raw_csv_rows = read_csv(RAW_CSV)
    db_raw_rows = [dict(r) for r in conn.execute("SELECT * FROM activity_raw ORDER BY rowid")]
    for cr, dr in zip(raw_csv_rows, db_raw_rows):
        for k in ("record_id", "site_name", "period", "category", "item", "quantity", "unit"):
            assert cr[k] == dr[k]

    # 檢查個別效果
    r13 = conn.execute("SELECT * FROM activity_clean WHERE record_id='R0013'").fetchone()
    assert (r13["status"], r13["exclude_reason"], r13["quantity_std"], r13["unit_std"]) == ("ok", None, 32296.0, "kWh")

    r27 = conn.execute("SELECT * FROM activity_clean WHERE record_id='R0027'").fetchone()
    assert (r27["status"], r27["exclude_reason"], r27["quantity_std"]) == ("ok", None, 99.842)

    r115_log = conn.execute(
        "SELECT review_status FROM validation_log WHERE record_id='R0115' AND error_type='duplicate'"
    ).fetchone()
    assert r115_log["review_status"] == "accepted"

    # 被拒絕的決策寫入 review_decision (applied=0) 與 validation_log (review_rejected)
    dec_rows = {r["decision_id"]: dict(r) for r in conn.execute("SELECT * FROM review_decision")}
    assert len(dec_rows) == 8
    assert dec_rows["D05"]["applied"] == 0 and dec_rows["D05"]["reject_reason"]
    rej_logs = conn.execute("SELECT COUNT(*) FROM validation_log WHERE error_type='review_rejected'").fetchone()[0]
    assert rej_logs == 4
    conn.close()


def test_review_rejects_site_unmatched_and_date_unparseable_correct():
    conn = db.connect(":memory:")
    db.run_script(conn, "schema.sql")
    db.run_script(conn, "views.sql")
    conn.executemany(
        "INSERT INTO sites (site_code, site_name) VALUES (?, ?)",
        [("TPE", "台北總部"), ("TYN", "桃園廠"), ("TXG", "台中倉儲"), ("KHH", "高雄辦公室")],
    )
    factors.load_config(conn)
    conn.executemany(
        "INSERT INTO activity_raw VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("R1", "未知廠區", "2025-01-01", "用電", "外購電力", "100", "kWh", "V1", "", "t.csv", "2025-01-01"),
            ("R2", "台北總部", "bad-date", "用電", "外購電力", "100", "kWh", "V2", "", "t.csv", "2025-01-01"),
        ],
    )
    normalize.normalize_all(conn)
    validate.validate_all(conn)

    res = review.apply_decisions(conn, [
        {"decision_id": "DS1", "record_id": "R1", "error_type": "site_unmatched", "decision": "correct",
         "corrected_quantity": "100", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        {"decision_id": "DD1", "record_id": "R2", "error_type": "date_unparseable", "decision": "correct",
         "corrected_quantity": "100", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
    ])
    assert res["applied"] == 0
    assert res["rejected"] == 2
    conn.close()


# ==================================================================
# 5. 係數版本管理與影響比較（§5）
# ==================================================================
def test_factor_active_validation_errors(tmp_path):
    # 多個 is_active=1 → ValueError
    cfg_multi = _copy_config_with_ef(tmp_path / "multi")
    ef_rows = read_csv(cfg_multi / "emission_factors.csv")
    for r in ef_rows:
        if r["factor_id"] == "EF-ELE-114":
            r["is_active"] = "1"
    write_csv(cfg_multi / "emission_factors.csv", list(ef_rows[0].keys()), ef_rows)

    with pytest.raises(ValueError, match="EF-ELE-114"):
        pipeline_run.run_pipeline(
            raw_path=RAW_CSV, db_path=tmp_path / "m.db", out_dir=tmp_path / "m_out", config_dir=cfg_multi
        )

    # 0 個 is_active=1 → ValueError
    cfg_zero = _copy_config_with_ef(tmp_path / "zero")
    ef_rows0 = read_csv(cfg_zero / "emission_factors.csv")
    for r in ef_rows0:
        if r["factor_id"] == "EF-ELE-114":
            r["is_active"] = "0"
    write_csv(cfg_zero / "emission_factors.csv", list(ef_rows0[0].keys()), ef_rows0)

    with pytest.raises(ValueError, match="EF-ELE-114"):
        pipeline_run.run_pipeline(
            raw_path=RAW_CSV, db_path=tmp_path / "z.db", out_dir=tmp_path / "z_out", config_dir=cfg_zero
        )


def test_factor_unknown_override_raises_value_error(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    with pytest.raises(ValueError, match="NO_SUCH_VER"):
        pipeline_run.run_pipeline(
            raw_path=RAW_CSV,
            db_path=tmp_path / "u.db",
            out_dir=tmp_path / "u_out",
            config_dir=cfg,
            factor_overrides={"EF-ELE-114": "NO_SUCH_VER"},
        )


def test_factor_override_updates_result_and_keeps_all_versions_in_db(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    out = tmp_path / "override_out"
    db_path = out / "pipeline.db"
    summary = pipeline_run.run_pipeline(
        raw_path=RAW_CSV,
        db_path=db_path,
        out_dir=out,
        config_dir=cfg,
        factor_overrides={"EF-ELE-114": "TEST_ALT_0467"},
    )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # DB 仍保留新舊兩個版本列
    ele_vers = {
        r["version"]
        for r in conn.execute("SELECT version FROM emission_factors WHERE factor_id='EF-ELE-114'")
    }
    assert ele_vers == {"114年度", "TEST_ALT_0467"}

    # inventory_result 使用覆寫後版本，且 Scope 2 合計 = Σ qty × 0.467
    res_vers = {
        r["factor_version"]
        for r in conn.execute("SELECT DISTINCT factor_version FROM inventory_result WHERE factor_id='EF-ELE-114'")
    }
    assert res_vers == {"TEST_ALT_0467"}

    sum_qty = sum(
        (to_decimal(r["quantity_std"]) for r in conn.execute(
            "SELECT quantity_std FROM activity_clean WHERE status='ok' AND item='外購電力'"
        )),
        Decimal(0),
    )
    conn.close()

    assert summary["py_totals"][2] == sum_qty * Decimal("0.467")
    snap_rows = read_csv(out / "factor_snapshot.csv")
    ele_snap = next(r for r in snap_rows if r["factor_id"] == "EF-ELE-114")
    assert ele_snap["version"] == "TEST_ALT_0467"


def test_compare_factors_denominator_incomparable_and_preserves_main_reports(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    out = tmp_path / "main_reports"
    # 先跑主報表並記錄 hash
    pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=out / "pipeline.db", out_dir=out, config_dir=cfg)
    main_files = ["inventory_summary.csv", "reconciliation.csv", "standard_worksheet.csv", "run_summary.md", "factor_snapshot.csv"]
    before_hashes = {f: _sha256(out / f) for f in main_files}

    # 1. 可直接比較情境：EF-ELE-114（0.466 vs 0.467）
    cmp_ok = compare_factors.compare(
        raw_path=RAW_CSV,
        factor_id="EF-ELE-114",
        old_version="114年度",
        new_version="TEST_ALT_0467",
        out_dir=out,
        config_dir=cfg,
    )
    assert cmp_ok["comparable"] is True
    assert cmp_ok["n_affected_records"] == 45
    assert cmp_ok["csv_path"].exists() and cmp_ok["md_path"].exists()

    s2 = next(r for r in cmp_ok["scope_rows"] if r["scope"] == 2)
    expected_ratio = (Decimal("0.467") - Decimal("0.466")) / Decimal("0.466")
    assert abs(s2["pct_ratio"] - expected_ratio) < Decimal("1e-12")
    assert s2["pct_denominator"] == "old"

    md_text = cmp_ok["md_path"].read_text(encoding="utf-8")
    assert "分母為 old" in md_text
    assert "數值差異不代表哪個版本較正確；不會改寫既有盤查結果" in md_text

    # 2. 不可直接比較情境：EF-HSR（kgCO2e/pkm vs kgCO2e/trip）
    cmp_bad = compare_factors.compare(
        raw_path=RAW_CSV,
        factor_id="EF-HSR",
        old_version="2018年公告",
        new_version="TEST_UNIT_TRIP",
        out_dir=out,
        config_dir=cfg,
    )
    assert cmp_bad["comparable"] is False
    assert all(r["pct_diff"] == "不可直接比較" for r in cmp_bad["factor_rows"])
    assert all(r["pct_diff"] == "不可直接比較" for r in cmp_bad["scope_rows"])
    assert "不可直接比較" in cmp_bad["md_path"].read_text(encoding="utf-8")

    # 3. 主報表完全未被 compare 覆蓋
    after_hashes = {f: _sha256(out / f) for f in main_files}
    assert before_hashes == after_hashes


def test_factor_csv_without_is_active_column_defaults_to_1(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    ef_rows = read_csv(CONFIG_DIR / "emission_factors.csv")
    cols_no_active = [c for c in ef_rows[0].keys() if c != "is_active"]
    write_csv(cfg / "emission_factors.csv", cols_no_active, ef_rows)

    out = tmp_path / "no_active_col_out"
    summary = pipeline_run.run_pipeline(
        raw_path=RAW_CSV, db_path=out / "pipeline.db", out_dir=out, config_dir=cfg
    )
    assert summary["py_totals"][2] == Decimal("954753.9412")


def test_compare_factors_zero_old_scope_shows_uncalculable(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    # 建立一份只有外購電力（Scope 2）的 raw CSV，使 Scope 1 與 Scope 3 的 old_kg 均為 0
    raw_subset = tmp_path / "only_ele.csv"
    all_raw = read_csv(RAW_CSV)
    ele_only = [r for r in all_raw if r["item"] == "外購電力"][:8]
    write_csv(raw_subset, list(all_raw[0].keys()), ele_only)

    res = compare_factors.compare(
        raw_path=raw_subset,
        factor_id="EF-ELE-114",
        old_version="114年度",
        new_version="TEST_ALT_0467",
        out_dir=tmp_path / "zero_out",
        config_dir=cfg,
        sites_path=SITES_CSV,
    )
    s1 = next(r for r in res["scope_rows"] if r["scope"] == 1)
    assert s1["old_kg_dec"] == Decimal(0)
    assert s1["pct_diff"] == "不可計算"


def test_cli_run_and_compare(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    out = tmp_path / "cli_out"
    subprocess.run(
        [
            sys.executable, "-m", "pipeline.run",
            "--raw", str(RAW_CSV),
            "--db", str(out / "pipeline.db"),
            "--out", str(out),
            "--config-dir", str(cfg),
            "--review", str(CONFIG_DIR / "review_decisions.example.csv"),
            "--factor-version", "EF-ELE-114=TEST_ALT_0467",
        ],
        cwd=str(ROOT),
        check=True,
    )
    assert (out / "reconciliation_workbook.xlsx").exists()
    assert len(read_csv(out / "review_decisions.csv")) == 3

    subprocess.run(
        [
            sys.executable, "-m", "pipeline.compare_factors",
            "--raw", str(RAW_CSV),
            "--config-dir", str(cfg),
            "--factor", "EF-ELE-114",
            "--old", "114年度",
            "--new", "TEST_ALT_0467",
            "--out", str(out),
        ],
        cwd=str(ROOT),
        check=True,
    )
    assert any(out.glob("factor_impact_EF-ELE-114_*.csv"))


# ==================================================================
# 6. 簡報自動更新與重跑冪等（§7 & AC5）
# ==================================================================
def test_update_slides_idempotent_and_matches_reports(tmp_path):
    from pptx import Presentation
    from scripts import update_slides

    rep_out = tmp_path / "rep"
    pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=rep_out / "pipeline.db", out_dir=rep_out)

    tmp_pptx = tmp_path / "test_deck.pptx"
    shutil.copy(ROOT / "slides" / "carbon_inventory_pipeline.pptx", tmp_pptx)

    m1 = update_slides.update_presentation(pptx_path=tmp_pptx, reports_dir=rep_out)
    m2 = update_slides.update_presentation(pptx_path=tmp_pptx, reports_dir=rep_out)
    assert m1 == m2

    prs = Presentation(str(tmp_pptx))
    assert len(prs.slides) == 9
    full_text = "\n".join(
        sh.text_frame.text
        for s in prs.slides
        for sh in s.shapes
        if sh.has_text_frame
    )
    assert "Python 標準庫 + SQL" in full_text
    assert "pandas 規則檢查" not in full_text
    assert "31/31" in full_text
    assert "25.197850" in full_text
    assert "954.753941" in full_text
    assert "0.376839" in full_text
    assert "人工覆核與係數版本" in full_text
    assert "Demo 流程" in full_text


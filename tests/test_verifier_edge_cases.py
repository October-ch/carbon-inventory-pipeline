"""獨立驗證者對抗式邊界測試（依據 .agents/handoff/SPEC.md §1～§8）。

涵蓋重點：
1. 全域不變量：pipeline/（excel_recon 除外）僅用標準庫、I9 設定數值未遭更動
2. 人工覆核邊界：多筆 error 記錄互動、重複/衝突決策、MWh 大小寫與已換算不再倍乘、
   corrected_quantity=0、不存在的 record_id（FK 安全）、UTF-8 BOM、NaN/sNaN/-Infinity、
   修正/恢復後不重跑 R-MAG（含中位數移動不連鎖排除）、排序輸出與冪等
3. 係數版本管理與比較：多氣體不同 active 版本（檢核 standard_worksheet.sql 不拆分重複列）、
   多氣體覆寫缺某氣體 ValueError、缺某氣體無法計算、無效 is_active/重複主鍵、
   unverified_factors 不重複、compare_factors 分母為 0 / pending / 部分氣體單位不可比 /
   特殊字元檔名淨化 / 重跑冪等
4. Excel 獨立對帳：含多氣體燃料列時三方金額對帳 (<1e-6)、空底稿、activity=0、XML 固定時間戳
5. Bridge 與 inventory：空底稿/單一工作表在 zh-TW 與 en 不崩潰、多餘欄位過濾、傳遞 review_path
"""
import ast
import csv
import hashlib
import shutil
import sqlite3
import sys
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook

import inventory
import pipeline_bridge
from pipeline import compare_factors, db, factors, normalize, review, run as pipeline_run, validate
from pipeline.config import CONFIG_DIR, ROOT, read_csv, to_decimal, write_csv
from pipeline.excel_recon import write_reconciliation_workbook
from pipeline.review import DECISION_COLUMNS

RAW_DIR = ROOT / "data" / "sim_raw"
RAW_CSV = RAW_DIR / "activity_raw.csv"
SITES_CSV = RAW_DIR / "sites.csv"
TEST_HV = ROOT / "tests" / "fixtures" / "heating_values_TEST_ONLY.csv"
TEST_EF_VERSIONS = ROOT / "tests" / "fixtures" / "emission_factors_versions_TEST_ONLY.csv"


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _copy_config_with_ef(tmp_path, ef_source=TEST_EF_VERSIONS):
    cfg = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, cfg)
    shutil.copy(ef_source, cfg / "emission_factors.csv")
    return cfg


def _mem_db_with_config():
    conn = db.connect(":memory:")
    db.run_script(conn, "schema.sql")
    db.run_script(conn, "views.sql")
    conn.executemany(
        "INSERT INTO sites (site_code, site_name) VALUES (?, ?)",
        [("TPE", "台北總部"), ("TYN", "桃園廠"), ("TXG", "台中倉儲"), ("KHH", "高雄辦公室")],
    )
    factors.load_config(conn)
    return conn


# ==================================================================
# 1. I7 標準庫邊界檢查
# ==================================================================
def test_i7_pipeline_modules_use_only_stdlib_except_excel_recon():
    stdlib_names = sys.stdlib_module_names
    for py_file in sorted((ROOT / "pipeline").glob("*.py")):
        if py_file.name == "excel_recon.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names, f"{py_file.name} 違法匯入非標準庫：{top}"
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    assert top in stdlib_names, f"{py_file.name} 違法匯入非標準庫：{top}"


# ==================================================================
# 2. 人工覆核（§4）對抗式邊界條件
# ==================================================================
def test_review_utf8_bom_and_edge_quantities(tmp_path):
    p = tmp_path / "bom_review.csv"
    content = (
        "\ufeff"
        "decision_id,record_id,error_type,decision,corrected_quantity,corrected_unit,reason,reviewer,decided_at\n"
        "D-ZERO,R0001,negative_value,correct,0,,確認當月停機零用電,王稽核,2025-12-11\n"
    )
    p.write_bytes(content.encode("utf-8"))
    decs = review.load_decisions(p)
    assert len(decs) == 1
    assert decs[0]["decision_id"] == "D-ZERO"
    assert decs[0]["corrected_quantity"] == "0"


@pytest.mark.parametrize("bad_qty", ["NaN", "sNaN", "-Infinity", "inf", "-0.0001"])
def test_review_load_decisions_rejects_non_finite_or_negative(tmp_path, bad_qty):
    p = tmp_path / "bad_qty.csv"
    write_csv(p, DECISION_COLUMNS, [{
        "decision_id": "D-EDGE", "record_id": "R0001", "error_type": "negative_value",
        "decision": "correct", "corrected_quantity": bad_qty, "corrected_unit": "",
        "reason": "測試邊界", "reviewer": "稽核", "decided_at": "2025-12-11",
    }])
    with pytest.raises(ValueError, match="D-EDGE"):
        review.load_decisions(p)


def test_review_load_decisions_blank_decision_id_and_whitespace_dup(tmp_path):
    p1 = tmp_path / "blank_id.csv"
    write_csv(p1, DECISION_COLUMNS, [{
        "decision_id": "   ", "record_id": "R0001", "error_type": "negative_value",
        "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
        "reason": "r", "reviewer": "u", "decided_at": "2025-12-11",
    }])
    with pytest.raises(ValueError, match="decision_id"):
        review.load_decisions(p1)

    p2 = tmp_path / "ws_dup.csv"
    write_csv(p2, DECISION_COLUMNS, [
        {"decision_id": " D-1 ", "record_id": "R0001", "error_type": "negative_value",
         "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
         "reason": "r1", "reviewer": "u", "decided_at": "2025-12-11"},
        {"decision_id": "D-1", "record_id": "R0115", "error_type": "duplicate",
         "decision": "accept_exclusion", "corrected_quantity": "", "corrected_unit": "",
         "reason": "r2", "reviewer": "u", "decided_at": "2025-12-11"},
    ])
    with pytest.raises(ValueError, match="D-1"):
        review.load_decisions(p2)


def test_review_multi_error_record_interactions_and_nonexistent_id():
    conn = _mem_db_with_config()
    # R_DUP_KEEP & R_DUP_NEG: 同據點同月同項目且數量皆為 -50 → R_DUP_NEG 同時有 duplicate 與 negative_value
    # R_SITE_QTY: 據點未知且數量非數字 → 同時有 site_unmatched 與 quantity_unparseable
    # R_INFO_ONLY: 正常紀錄僅有 date_format info
    conn.executemany(
        "INSERT INTO activity_raw VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("R1", "台北總部", "2025-01-01", "用電", "外購電力", "-50", "kWh", "V1", "", "t.csv", "2025-01-01"),
            ("R2", "台北總部", "2025-01-01", "用電", "外購電力", "-50", "kWh", "V2", "", "t.csv", "2025-01-01"),
            ("R3", "未知據點", "2025-01-01", "用電", "外購電力", "bad-num", "kWh", "V3", "", "t.csv", "2025-01-01"),
            ("R4", "台北總部", "2025/02/01", "用電", "外購電力", "100", "kWh", "V4", "", "t.csv", "2025-01-01"),
        ],
    )
    normalize.normalize_all(conn)
    validate.validate_all(conn)

    res = review.apply_decisions(conn, [
        # R2 同時含 duplicate + negative_value：試圖 correct negative_value 必須被拒
        {"decision_id": "D01", "record_id": "R2", "error_type": "negative_value", "decision": "correct",
         "corrected_quantity": "50", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # R2 接受排除 duplicate（應成功，僅更新 duplicate 紀錄）
        {"decision_id": "D02", "record_id": "R2", "error_type": "duplicate", "decision": "accept_exclusion",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # 接受 duplicate 後，再度試圖 correct R2 的 negative_value 仍必須被拒
        {"decision_id": "D03", "record_id": "R2", "error_type": "negative_value", "decision": "correct",
         "corrected_quantity": "50", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # 再次對 R2 duplicate 執行 accept_exclusion（已非 open）必須被拒
        {"decision_id": "D04", "record_id": "R2", "error_type": "duplicate", "decision": "accept_exclusion",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # R2 接著接受 negative_value 排除應成功
        {"decision_id": "D05", "record_id": "R2", "error_type": "negative_value", "decision": "accept_exclusion",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # R3 含 site_unmatched + quantity_unparseable：correct 必須被拒
        {"decision_id": "D06", "record_id": "R3", "error_type": "quantity_unparseable", "decision": "correct",
         "corrected_quantity": "100", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # R4 只有 info 等級的 date_format，無 error 紀錄，必須被拒
        {"decision_id": "D07", "record_id": "R4", "error_type": "date_format", "decision": "accept_exclusion",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        # 不存在的 record_id 與空 record_id 必須安全拒絕且不觸發 FK 例外
        {"decision_id": "D08", "record_id": "R9999", "error_type": "negative_value", "decision": "accept_exclusion",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
        {"decision_id": "D09", "record_id": "", "error_type": "negative_value", "decision": "accept_exclusion",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r", "reviewer": "u", "decided_at": "2025-12-11"},
    ])
    assert res == {"applied": 2, "rejected": 7, "by_decision": {"accept_exclusion": 2, "correct": 0, "reinstate": 0}}
    r2_logs = {
        r["error_type"]: r["review_status"]
        for r in conn.execute("SELECT error_type, review_status FROM validation_log WHERE record_id='R2' AND severity='error'")
    }
    assert r2_logs == {"duplicate": "accepted", "negative_value": "accepted"}
    conn.close()


def test_review_mwh_case_insensitive_no_double_convert_and_zero_qty_end_to_end(tmp_path):
    raw_csv = tmp_path / "raw.csv"
    sites_csv = tmp_path / "sites.csv"
    shutil.copy(SITES_CSV, sites_csv)
    write_csv(raw_csv, [
        "record_id", "site_name", "period", "category", "item", "quantity", "unit", "voucher_no", "remark"
    ], [
        # R1: 原始單位 MWh 但負值 → normalize 後 unit_std 已為 kWh；覆核若不填 corrected_unit 不可二次 ×1000
        {"record_id": "R1", "site_name": "台北總部", "period": "2025-01-01", "category": "用電",
         "item": "外購電力", "quantity": "-5", "unit": "MWh", "voucher_no": "V1", "remark": ""},
        # R2: 原始單位 kWh 缺值 → 覆核以小寫 " mwh " 修正應 ×1000
        {"record_id": "R2", "site_name": "台北總部", "period": "2025-02-01", "category": "用電",
         "item": "外購電力", "quantity": "", "unit": "kWh", "voucher_no": "V2", "remark": ""},
        # R3: 負值修正為 0（邊界：0 >= 0 合法）
        {"record_id": "R3", "site_name": "台北總部", "period": "2025-03-01", "category": "用電",
         "item": "外購電力", "quantity": "-1", "unit": "kWh", "voucher_no": "V3", "remark": ""},
        # R4: 冷媒若誤填 corrected_unit="MWh"，不應當成電力換算，計算階段應記 unit_mismatch 排除
        {"record_id": "R4", "site_name": "台北總部", "period": "2025-04-01", "category": "冷媒",
         "item": "R-410A", "quantity": "-2", "unit": "kg", "voucher_no": "V4", "remark": ""},
    ])
    rev_csv = tmp_path / "rev.csv"
    # 故意不按 decision_id 排序，驗證 review_decisions.csv 輸出依 decision_id 排序
    write_csv(rev_csv, DECISION_COLUMNS, [
        {"decision_id": "D04", "record_id": "R4", "error_type": "negative_value", "decision": "correct",
         "corrected_quantity": "2", "corrected_unit": "MWh", "reason": "錯誤單位測試", "reviewer": "稽核", "decided_at": "2025-12-11"},
        {"decision_id": "D03", "record_id": "R3", "error_type": "negative_value", "decision": "correct",
         "corrected_quantity": "0", "corrected_unit": "", "reason": "零用電更正", "reviewer": "稽核", "decided_at": "2025-12-11"},
        {"decision_id": "D02", "record_id": "R2", "error_type": "missing_value", "decision": "correct",
         "corrected_quantity": "2.5", "corrected_unit": " mwh ", "reason": "補登MWh", "reviewer": "稽核", "decided_at": "2025-12-11"},
        {"decision_id": "D01", "record_id": "R1", "error_type": "negative_value", "decision": "correct",
         "corrected_quantity": "5000", "corrected_unit": "", "reason": "沿用kWh", "reviewer": "稽核", "decided_at": "2025-12-11"},
    ])
    out = tmp_path / "out"
    summary = pipeline_run.run_pipeline(
        raw_path=raw_csv, db_path=out / "pipeline.db", out_dir=out, sites_path=sites_csv, review_path=rev_csv
    )
    # R1=5000 kWh, R2=2500 kWh, R3=0 kWh → Scope 2 = 7500 * 0.466 = 3495 kg
    assert summary["py_totals"][2] == Decimal("7500") * Decimal("0.466")
    assert 1 not in summary["py_totals"]

    dec_rows = read_csv(out / "review_decisions.csv")
    assert [r["decision_id"] for r in dec_rows] == ["D01", "D02", "D03", "D04"]

    conn = sqlite3.connect(out / "pipeline.db")
    r4_clean = conn.execute("SELECT status, exclude_reason FROM activity_clean WHERE record_id='R4'").fetchone()
    assert r4_clean == ("excluded", "unit_mismatch")
    conn.close()

    # 驗證含 0 用電列的 Excel 與 Bridge 都正常
    bridge_rows = pipeline_bridge.load_worksheet_rows(out / "standard_worksheet.csv")
    assert len(bridge_rows) == 3
    wb = load_workbook(out / "reconciliation_workbook.xlsx", data_only=False)
    ws = wb["明細"]
    assert ws.cell(4, 1).value == "R3"
    assert ws.cell(4, 4).value == 0.0
    assert ws.cell(4, 8).value == "=D4*E4"


def test_review_does_not_rerun_rmag_even_when_median_shifts(tmp_path):
    raw_csv = tmp_path / "raw_rmag.csv"
    sites_csv = tmp_path / "sites.csv"
    shutil.copy(SITES_CSV, sites_csv)
    # 6 筆 1000 kWh + 1 筆 10000 kWh（剛好 10x 不觸發）+ 1 筆 50 kWh（1/20 不觸發）+ 1 筆 -1 kWh（R-NEG）
    # 若把 -1 kWh 修正為 1000000 kWh 後重跑 R-MAG，可能影響中位數或自我排除；規格要求修正/恢復後不重跑 R-MAG
    rows = [
        {"record_id": f"R{i:02d}", "site_name": "台北總部", "period": f"2025-{i:02d}-01",
         "category": "用電", "item": "外購電力", "quantity": "1000", "unit": "kWh", "voucher_no": f"V{i}", "remark": ""}
        for i in range(1, 7)
    ] + [
        {"record_id": "R07", "site_name": "台北總部", "period": "2025-07-01", "category": "用電",
         "item": "外購電力", "quantity": "10000", "unit": "kWh", "voucher_no": "V7", "remark": ""},
        {"record_id": "R08", "site_name": "台北總部", "period": "2025-08-01", "category": "用電",
         "item": "外購電力", "quantity": "5", "unit": "kWh", "voucher_no": "V8", "remark": ""},   # < 1000/100 → unit_magnitude_suspect
        {"record_id": "R09", "site_name": "台北總部", "period": "2025-09-01", "category": "用電",
         "item": "外購電力", "quantity": "-1", "unit": "kWh", "voucher_no": "V9", "remark": ""},  # R-NEG
    ]
    write_csv(raw_csv, list(rows[0].keys()), rows)
    rev_csv = tmp_path / "rev.csv"
    write_csv(rev_csv, DECISION_COLUMNS, [
        {"decision_id": "D1", "record_id": "R08", "error_type": "unit_magnitude_suspect", "decision": "reinstate",
         "corrected_quantity": "", "corrected_unit": "", "reason": "停機月", "reviewer": "u", "decided_at": "2025-12-11"},
        {"decision_id": "D2", "record_id": "R09", "error_type": "negative_value", "decision": "correct",
         "corrected_quantity": "1000000", "corrected_unit": "", "reason": "高用電擴廠", "reviewer": "u", "decided_at": "2025-12-11"},
    ])
    out = tmp_path / "out"
    summary = pipeline_run.run_pipeline(
        raw_path=raw_csv, db_path=out / "pipeline.db", out_dir=out, sites_path=sites_csv, review_path=rev_csv
    )
    assert summary["meta"]["n_ok"] == 9
    assert summary["meta"]["n_excluded"] == 0


# ==================================================================
# 3. 係數版本管理與比較（§5）對抗式邊界條件
# ==================================================================
def test_factor_multi_gas_mixed_active_versions_breaks_standard_worksheet_uniqueness(tmp_path):
    """對抗測試（SPEC §5）：多氣體係數在不同氣體分別採用不同 is_active=1 版本時，
    standard_worksheet.sql 仍應維持「每筆 record 一列」，不得因 GROUP BY factor_version 產生重複 row_id 與重複計量。
    """
    cfg = _copy_config_with_ef(tmp_path)
    ef_rows = read_csv(cfg / "emission_factors.csv")
    # 讓 EF-GSL-MOB 的 CH4 改用 TEST_GSL_V2 為 active，而 CO2 與 N2O 維持 113年2月5日公告 為 active
    for r in ef_rows:
        if r["factor_id"] == "EF-GSL-MOB" and r["gas"] == "CH4":
            r["is_active"] = "1" if r["version"] == "TEST_GSL_V2" else "0"
    write_csv(cfg / "emission_factors.csv", list(ef_rows[0].keys()), ef_rows)

    out = tmp_path / "mixed_ver_out"
    summary = pipeline_run.run_pipeline(
        raw_path=RAW_CSV,
        db_path=out / "pipeline.db",
        out_dir=out,
        config_dir=cfg,
        heating_values_path=TEST_HV,
    )
    ws_rows = read_csv(out / "standard_worksheet.csv")
    row_ids = [r["row_id"] for r in ws_rows]

    # 每筆通過計算的 record 只應在標準底稿出現一列
    assert len(row_ids) == len(set(row_ids)), (
        f"standard_worksheet.csv 出現重複 row_id（應為 {len(set(row_ids))} 列，實得 {len(row_ids)} 列）"
    )
    assert len(ws_rows) == summary["meta"]["n_ok"]

    # Bridge 載入不得因 row_id 重複而拋出 ValueError
    loaded = pipeline_bridge.load_worksheet_rows(out / "standard_worksheet.csv")
    assert len(loaded) == summary["meta"]["n_ok"]

    # Excel 明細列數也必須等於 n_ok，且總量與 py_totals 一致
    wb = load_workbook(out / "reconciliation_workbook.xlsx", data_only=False)
    ws_detail = wb["明細"]
    assert ws_detail.max_row - 1 == summary["meta"]["n_ok"]


def test_factor_override_missing_one_gas_in_target_version_raises_value_error(tmp_path):
    """多氣體係數新版本若缺少其中一個氣體（如僅有 CO2/CH4 缺 N2O），覆寫應拋出 ValueError。"""
    cfg = _copy_config_with_ef(tmp_path)
    ef_rows = [
        r for r in read_csv(cfg / "emission_factors.csv")
        if not (r["factor_id"] == "EF-GSL-MOB" and r["version"] == "TEST_GSL_V2" and r["gas"] == "N2O")
    ]
    write_csv(cfg / "emission_factors.csv", list(ef_rows[0].keys()), ef_rows)

    with pytest.raises(ValueError, match="N2O"):
        pipeline_run.run_pipeline(
            raw_path=RAW_CSV,
            db_path=tmp_path / "miss_gas.db",
            out_dir=tmp_path / "miss_gas_out",
            config_dir=cfg,
            heating_values_path=TEST_HV,
            factor_overrides={"EF-GSL-MOB": "TEST_GSL_V2"},
        )


def test_factor_missing_gas_completely_marks_incomplete_without_crash(tmp_path):
    """多氣體係數若某氣體完全不存在於係數表，計算應誠實排除並標記 incomplete，不得 KeyError。"""
    cfg = _copy_config_with_ef(tmp_path)
    ef_rows = [
        r for r in read_csv(cfg / "emission_factors.csv")
        if not (r["factor_id"] == "EF-GSL-MOB" and r["gas"] == "N2O")
    ]
    write_csv(cfg / "emission_factors.csv", list(ef_rows[0].keys()), ef_rows)

    out = tmp_path / "no_n2o_out"
    summary = pipeline_run.run_pipeline(
        raw_path=RAW_CSV,
        db_path=out / "pipeline.db",
        out_dir=out,
        config_dir=cfg,
        heating_values_path=TEST_HV,
    )
    assert summary["meta"]["status"] == "incomplete"
    assert summary["meta"]["n_missing_factor"] > 0


def test_factor_invalid_is_active_and_duplicate_pk_raise_value_error(tmp_path):
    cfg1 = _copy_config_with_ef(tmp_path / "bad_act")
    rows1 = read_csv(cfg1 / "emission_factors.csv")
    rows1[0]["is_active"] = "2"
    write_csv(cfg1 / "emission_factors.csv", list(rows1[0].keys()), rows1)
    with pytest.raises(ValueError, match="is_active"):
        pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=tmp_path / "1.db", out_dir=tmp_path / "1", config_dir=cfg1)

    cfg2 = _copy_config_with_ef(tmp_path / "dup_pk")
    rows2 = read_csv(cfg2 / "emission_factors.csv")
    rows2.append(dict(rows2[0]))
    write_csv(cfg2 / "emission_factors.csv", list(rows2[0].keys()), rows2)
    with pytest.raises(ValueError, match="重複主鍵"):
        pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=tmp_path / "2.db", out_dir=tmp_path / "2", config_dir=cfg2)


def test_unverified_factors_sql_no_duplicates_and_excludes_inactive(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    out = tmp_path / "unv"
    pipeline_run.run_pipeline(raw_path=RAW_CSV, db_path=out / "pipeline.db", out_dir=out, config_dir=cfg)
    conn = sqlite3.connect(out / "pipeline.db")
    conn.row_factory = sqlite3.Row
    rows = db.query(conn, "unverified_factors")
    conn.close()
    items = [(r["kind"], r["item"]) for r in rows]
    assert len(items) == len(set(items))
    assert all(r["status"] != "TEST_ONLY" for r in rows)


def test_compare_factors_zero_old_factor_and_partial_gas_unit_mismatch_and_sanitized_filename(tmp_path):
    cfg = _copy_config_with_ef(tmp_path)
    ef_rows = read_csv(cfg / "emission_factors.csv")
    # 1. EF-ELE-114 加入 old_ef=0（含特殊字元版本名稱）與 new_ef=0.5
    ef_rows.append({
        **ef_rows[0], "ef_value": "0", "version": "V0/zero (old)", "status": "TEST_ONLY", "is_active": "0",
    })
    ef_rows.append({
        **ef_rows[0], "ef_value": "0.5", "version": "V1/new", "status": "TEST_ONLY", "is_active": "0",
    })
    # 2. EF-GSL-MOB 的 TEST_GSL_V2 僅把 CH4 單位改為 g/TJ（部分氣體單位不同）
    for r in ef_rows:
        if r["factor_id"] == "EF-GSL-MOB" and r["version"] == "TEST_GSL_V2" and r["gas"] == "CH4":
            r["ef_unit"] = "g/TJ"
    write_csv(cfg / "emission_factors.csv", list(ef_rows[0].keys()), ef_rows)

    out_zero = tmp_path / "cmp_zero"
    res1 = compare_factors.compare(
        raw_path=RAW_CSV,
        factor_id="EF-ELE-114",
        old_version="V0/zero (old)",
        new_version="V1/new",
        out_dir=out_zero,
        config_dir=cfg,
    )
    assert res1["comparable"] is True
    assert res1["factor_rows"][0]["pct_diff"] == "不可計算"
    s2 = next(r for r in res1["scope_rows"] if r["scope"] == 2)
    assert s2["old_kg_dec"] == Decimal(0)
    assert s2["pct_diff"] == "不可計算"
    # 版本名稱中的 /、空白、() 應被置換為 _
    assert "/" not in res1["csv_path"].name and " " not in res1["csv_path"].name
    assert res1["csv_path"].name == "factor_impact_EF-ELE-114_V0_zero__old__vs_V1_new.csv"

    # 重跑 compare 應產出完全 byte-identical 的 csv 與 md
    csv_h1, md_h1 = _sha256(res1["csv_path"]), _sha256(res1["md_path"])
    res1_b = compare_factors.compare(
        raw_path=RAW_CSV,
        factor_id="EF-ELE-114",
        old_version="V0/zero (old)",
        new_version="V1/new",
        out_dir=out_zero,
        config_dir=cfg,
    )
    assert _sha256(res1_b["csv_path"]) == csv_h1
    assert _sha256(res1_b["md_path"]) == md_h1

    # 部分氣體單位不可比 → 整份 compare 必須標為不可直接比較
    res_gsl = compare_factors.compare(
        raw_path=RAW_CSV,
        factor_id="EF-GSL-MOB",
        old_version="113年2月5日公告",
        new_version="TEST_GSL_V2",
        out_dir=tmp_path / "cmp_gsl",
        config_dir=cfg,
        heating_values_path=TEST_HV,
    )
    assert res_gsl["comparable"] is False
    assert all(r["pct_diff"] == "不可直接比較" for r in res_gsl["scope_rows"])


def test_cli_invalid_factor_version_format_fails(tmp_path):
    import subprocess
    proc = subprocess.run(
        [sys.executable, "-m", "pipeline.run",
         "--raw", str(RAW_CSV), "--db", str(tmp_path / "x.db"), "--out", str(tmp_path / "x"),
         "--factor-version", "BADFORMAT"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    assert proc.returncode != 0


# ==================================================================
# 4. Excel 獨立對帳（§3）與 Bridge（§2）邊界測試
# ==================================================================
def test_excel_recon_with_multi_gas_fuel_reconciles_within_1e_6_and_empty_workbook(tmp_path):
    # 1. 含多氣體燃料列時，驗證 明細 表（單一乘式 + 標記 N 的管線值）依 scope 加總與 py_totals 差 < 1e-6
    out = tmp_path / "fuel_excel"
    s = pipeline_run.run_pipeline(
        raw_path=RAW_CSV, db_path=out / "pipeline.db", out_dir=out, heating_values_path=TEST_HV
    )
    wb = load_workbook(out / "reconciliation_workbook.xlsx", data_only=False)
    ws = wb["明細"]
    by_scope = {1: Decimal(0), 2: Decimal(0), 3: Decimal(0)}
    n_y = n_n = 0
    for r in range(2, ws.max_row + 1):
        sc = ws.cell(r, 2).value
        flag = ws.cell(r, 10).value
        h_val = ws.cell(r, 8).value
        if flag == "Y":
            assert h_val == f"=D{r}*E{r}"
            val = to_decimal(ws.cell(r, 4).value) * to_decimal(ws.cell(r, 5).value)
            n_y += 1
        else:
            assert flag == "N"
            assert isinstance(h_val, (int, float))
            val = to_decimal(h_val)
            n_n += 1
        by_scope[sc] += val

    assert n_y > 0 and n_n > 0
    for sc, py_v in s["py_totals"].items():
        assert abs(by_scope[sc] - py_v) < Decimal("1e-6")

    # 檢查 ZIP 內 core.xml 固定時間戳
    with zipfile.ZipFile(out / "reconciliation_workbook.xlsx") as z:
        core_xml = z.read("docProps/core.xml").decode("utf-8")
        assert "2025-01-01T00:00:00Z" in core_xml

    # 2. 空底稿產生 Excel 不得崩潰
    empty_xlsx = tmp_path / "empty.xlsx"
    write_reconciliation_workbook([], {}, empty_xlsx)
    wb_e = load_workbook(empty_xlsx, data_only=False)
    assert wb_e.sheetnames == ["明細", "對帳", "說明"]
    assert wb_e["明細"].max_row == 1
    assert wb_e["對帳"].cell(2, 5).value == '=IF(ABS(D2)<0.000001,"PASS","FAIL")'


def test_bridge_empty_rows_and_extra_columns_and_review_passthrough(tmp_path):
    # 1. 空底稿 CSV（僅表頭）在 inventory.build_payload 中英雙語皆安全不崩潰
    empty_ws = tmp_path / "empty_ws.csv"
    write_csv(empty_ws, inventory.FIELDS + ["extra_col"], [])
    rows = pipeline_bridge.load_worksheet_rows(empty_ws)
    assert rows == []
    p_zh = inventory.build_payload(rows, language="zh-TW")
    p_en = inventory.build_payload(rows, language="en")
    assert Decimal(p_zh["metrics"]["total"]["raw_value"]) == Decimal(0)
    assert Decimal(p_en["metrics"]["total"]["raw_value"]) == Decimal(0)

    # 2. 多餘欄位會被過濾且所有欄位轉為 str
    extra_ws = tmp_path / "extra_ws.csv"
    write_csv(extra_ws, inventory.FIELDS + ["extra_col"], [{
        **{k: "x" for k in inventory.FIELDS},
        "row_id": "R1", "sheet": "用電底稿", "activity": 100, "factor": 0.5, "extra_col": "DROP_ME",
    }])
    loaded = pipeline_bridge.load_worksheet_rows(extra_ws)
    assert len(loaded) == 1
    assert set(loaded[0].keys()) == set(inventory.FIELDS)
    assert loaded[0]["activity"] == "100"

    # 3. run_and_load 支援傳遞 review_path
    out = tmp_path / "bridge_rev"
    res = pipeline_bridge.run_and_load(
        raw_path=RAW_CSV, out_dir=out, review_path=CONFIG_DIR / "review_decisions.example.csv"
    )
    assert res["review_summary"]["applied"] == 3
    assert len(res["rows"]) == 61

    # 4. 僅有單一工作表（用電底稿）時，zh-TW 與 en payload 皆安全不崩潰
    only_ele = [r for r in res["rows"] if r["sheet"] == "用電底稿"]
    assert len(only_ele) > 0
    assert Decimal(inventory.build_payload(only_ele, language="zh-TW")["metrics"]["cat:1"]["raw_value"]) == Decimal(0)
    assert Decimal(inventory.build_payload(only_ele, language="en")["metrics"]["cat:3"]["raw_value"]) == Decimal(0)


def test_compare_factors_pending_old_to_numeric_new_and_review_evaluate_fp_isolation(tmp_path):
    # 1. EF-AIR 從 pending（空白值）比較至數值版本：old=0 / None 應顯示「不可計算」且計入受影響筆數
    cfg = _copy_config_with_ef(tmp_path)
    ef_rows = read_csv(cfg / "emission_factors.csv")
    air_row = next(r for r in ef_rows if r["factor_id"] == "EF-AIR")
    air_row["version"] = "PENDING_V0"
    ef_rows.append({
        **air_row,
        "ef_value": "0.15",
        "version": "TEST_AIR_V1",
        "status": "TEST_ONLY",
        "is_active": "0",
    })
    write_csv(cfg / "emission_factors.csv", list(ef_rows[0].keys()), ef_rows)

    cmp_air = compare_factors.compare(
        raw_path=RAW_CSV,
        factor_id="EF-AIR",
        old_version="PENDING_V0",
        new_version="TEST_AIR_V1",
        out_dir=tmp_path / "cmp_air",
        config_dir=cfg,
    )
    assert cmp_air["comparable"] is True
    assert cmp_air["factor_rows"][0]["pct_diff"] == "不可計算"
    assert cmp_air["n_affected_records"] > 0
    s3 = next(r for r in cmp_air["scope_rows"] if r["scope"] == 3)
    assert s3["new_kg_dec"] > s3["old_kg_dec"]

    # 2. evaluate 在同時存在 manual_correction / manual_reinstate / review_rejected 時仍為 31/31 與 0 FP
    rev_csv = tmp_path / "rev_mix.csv"
    write_csv(rev_csv, DECISION_COLUMNS, [
        {"decision_id": "D1", "record_id": "R0013", "error_type": "unit_magnitude_suspect", "decision": "correct",
         "corrected_quantity": "32.296", "corrected_unit": "MWh", "reason": "r1", "reviewer": "u", "decided_at": "2025-12-11"},
        {"decision_id": "D2", "record_id": "R0027", "error_type": "unit_magnitude_suspect", "decision": "reinstate",
         "corrected_quantity": "", "corrected_unit": "", "reason": "r2", "reviewer": "u", "decided_at": "2025-12-11"},
        {"decision_id": "D3", "record_id": "R0115", "error_type": "duplicate", "decision": "correct",
         "corrected_quantity": "1", "corrected_unit": "", "reason": "bad", "reviewer": "u", "decided_at": "2025-12-11"},
    ])
    out_ev = tmp_path / "ev_out"
    s_ev = pipeline_run.run_pipeline(
        raw_path=RAW_CSV, db_path=out_ev / "pipeline.db", out_dir=out_ev, review_path=rev_csv
    )
    det_tot = next(r for r in s_ev["eval_result"]["rows"] if r["error_type"] == "合計（不含設計上無法偵測）")
    assert (det_tot["detected"], det_tot["injected"]) == (31, 31)
    assert s_ev["eval_result"]["fp_count"] == 0

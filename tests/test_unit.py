"""單元測試（A11）：日期解析五種格式、MWh 換算、五條檢核規則、燃料計算公式。"""
from decimal import Decimal

import pytest

from pipeline import calculate, db, factors, normalize, validate
from pipeline.config import KCAL_TO_TJ


def _mem_db():
    """建立記憶體內 SQLite 並初始化 schema、views、據點與排放源。"""
    conn = db.connect(":memory:")
    db.run_script(conn, "schema.sql")
    db.run_script(conn, "views.sql")
    conn.executemany(
        "INSERT INTO sites (site_code, site_name) VALUES (?, ?)",
        [("TPE", "台北總部"), ("TYN", "桃園廠"), ("TXG", "台中倉儲"), ("KHH", "高雄辦公室")],
    )
    conn.executemany(
        "INSERT INTO site_alias (alias, site_code) VALUES (?, ?)",
        [("Taipei HQ", "TPE"), ("桃園工廠", "TYN")],
    )
    factors.load_config(conn)
    return conn


def _add_raw(conn, rid, site="台北總部", period="2025-01-01", category="用電",
             item="外購電力", qty="1000", unit="kWh"):
    conn.execute(
        "INSERT INTO activity_raw (record_id, site_name, period, category, item, quantity, unit, "
        "voucher_no, remark, source_file, loaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (rid, site, period, category, item, qty, unit, f"V-{rid}", "", "test.csv", "2025-01-01T00:00:00Z"),
    )


# ------------------------------------------------------------------
# 1. 日期解析（五種格式 + 無法解析）
# ------------------------------------------------------------------
@pytest.mark.parametrize("raw_text,expected,is_std", [
    ("2025-03-01", "2025-03-01", True),     # YYYY-MM-DD（標準）
    ("2025/3/1",   "2025-03-01", False),    # YYYY/M/D
    ("114/03/01",  "2025-03-01", False),    # 民國 YYY/MM/DD
    ("2025.06",    "2025-06-01", False),    # YYYY.MM
    ("09/2025",    "2025-09-01", False),    # MM/YYYY
])
def test_parse_period_five_formats(raw_text, expected, is_std):
    period, std = normalize.parse_period(raw_text)
    assert period == expected
    assert std is is_std


@pytest.mark.parametrize("bad_text", ["", "2025-13-01", "not-a-date", "20250301"])
def test_parse_period_invalid(bad_text):
    period, std = normalize.parse_period(bad_text)
    assert period is None
    assert std is False


# ------------------------------------------------------------------
# 2. MWh 換算與據點別名
# ------------------------------------------------------------------
def test_convert_unit_mwh_to_kwh():
    qty_std, unit_std, converted = normalize.convert_unit("外購電力", Decimal("21.861"), "MWh")
    assert qty_std == Decimal("21861.000")
    assert unit_std == "kWh"
    assert converted is True

    qty_std2, unit_std2, converted2 = normalize.convert_unit("外購電力", Decimal("1000"), "kWh")
    assert qty_std2 == Decimal("1000")
    assert unit_std2 == "kWh"
    assert converted2 is False


def test_normalize_site_alias_and_unmatched():
    conn = _mem_db()
    lookup = normalize.build_site_lookup(conn)
    assert normalize.normalize_site("台北總部", lookup) == ("TPE", "台北總部", True)
    assert normalize.normalize_site("  taipei hq ", lookup) == ("TPE", "台北總部", False)
    assert normalize.normalize_site("未知據點", lookup) == (None, None, False)
    conn.close()


# ------------------------------------------------------------------
# 3. 五條檢核規則（R-DUP、R-MISSING、R-NEG、R-MAG、R-MONTH）
# ------------------------------------------------------------------
def test_rule_dup_keeps_smallest_record_id():
    conn = _mem_db()
    _add_raw(conn, "R0001", qty="1000")
    _add_raw(conn, "R0002", qty="1000")
    normalize.normalize_all(conn)
    assert validate.rule_dup(conn) == 1
    rows = {r["record_id"]: (r["status"], r["exclude_reason"])
            for r in conn.execute("SELECT record_id, status, exclude_reason FROM activity_clean")}
    assert rows["R0001"] == ("ok", None)
    assert rows["R0002"] == ("excluded", "duplicate")
    conn.close()


def test_rule_missing():
    conn = _mem_db()
    _add_raw(conn, "R0001", qty="")
    _add_raw(conn, "R0002", qty="500")
    normalize.normalize_all(conn)
    assert validate.rule_missing(conn) == 1
    r1 = conn.execute("SELECT status, exclude_reason FROM activity_clean WHERE record_id='R0001'").fetchone()
    assert (r1["status"], r1["exclude_reason"]) == ("excluded", "missing_value")
    conn.close()


def test_rule_negative():
    conn = _mem_db()
    _add_raw(conn, "R0001", qty="-12.5")
    _add_raw(conn, "R0002", qty="12.5")
    normalize.normalize_all(conn)
    assert validate.rule_negative(conn) == 1
    r1 = conn.execute("SELECT status, exclude_reason FROM activity_clean WHERE record_id='R0001'").fetchone()
    assert (r1["status"], r1["exclude_reason"]) == ("excluded", "negative_value")
    conn.close()


def test_rule_magnitude_outlier_and_suspect_after_mwh_conversion():
    conn = _mem_db()
    # 6 筆正常 + 1 筆 MWh（換算後正常）+ 1 筆 50x outlier + 1 筆 1/1000 unit_magnitude_suspect
    for m in range(1, 7):
        _add_raw(conn, f"R000{m}", period=f"2025-{m:02d}-01", qty="30000")
    _add_raw(conn, "R0007", period="2025-07-01", qty="31.5", unit="MWh")       # 換算成 31500 kWh，應通過
    _add_raw(conn, "R0008", period="2025-08-01", qty="1500000", unit="kWh")    # 50x → outlier
    _add_raw(conn, "R0009", period="2025-09-01", qty="30.0", unit="kWh")       # 1/1000 → unit_magnitude_suspect
    normalize.normalize_all(conn)
    assert validate.rule_magnitude(conn) == 2
    rows = {r["record_id"]: (r["status"], r["exclude_reason"])
            for r in conn.execute("SELECT record_id, status, exclude_reason FROM activity_clean")}
    assert rows["R0007"] == ("ok", None)
    assert rows["R0008"] == ("excluded", "outlier")
    assert rows["R0009"] == ("excluded", "unit_magnitude_suspect")
    conn.close()


def test_rule_month_detects_only_missing_and_ignores_excluded_present_month():
    conn = _mem_db()
    # 台北總部外購電力只缺 2025-02；2025-01 有紀錄但為負值（被排除，不應再報缺月）
    _add_raw(conn, "R0001", site="台北總部", period="2025-01-01", qty="-100")
    for m in range(3, 13):
        _add_raw(conn, f"R{m:04d}", site="台北總部", period=f"2025-{m:02d}-01", qty="30000")
    normalize.normalize_all(conn)
    validate.rule_negative(conn)
    validate.rule_month(conn, year=2025)
    tpe_ele_gaps = [r["detail"] for r in conn.execute(
        "SELECT detail FROM validation_log WHERE error_type='missing_month' AND detail LIKE 'TPE %外購電力%'")]
    assert len(tpe_ele_gaps) == 1
    assert "2025-02" in tpe_ele_gaps[0]
    conn.close()


# ------------------------------------------------------------------
# 4. 燃料公式與 R-410A 推導值（Decimal 精確計算）
# ------------------------------------------------------------------
def test_calc_fuel_formula():
    liters = Decimal("450")
    ncv = Decimal("9000")  # TEST_ONLY 測試值
    efs = {"CO2": Decimal("74100"), "CH4": Decimal("3"), "N2O": Decimal("0.6")}
    gwps = {"CO2": Decimal("1"), "CH4_fossil": Decimal("30"), "N2O": Decimal("265")}
    res = calculate.calc_fuel(liters, ncv, efs, gwps)

    expected_tj = liters * ncv * KCAL_TO_TJ
    assert res["CO2"]["tj"] == expected_tj
    assert res["CO2"]["co2e_kg"] == expected_tj * Decimal("74100") * Decimal("1")
    assert res["CH4"]["co2e_kg"] == expected_tj * Decimal("3") * Decimal("30")
    assert res["N2O"]["co2e_kg"] == expected_tj * Decimal("0.6") * Decimal("265")


def test_r410a_derived_gwp():
    gwps = {"HFC-32": Decimal("677"), "HFC-125": Decimal("3170")}
    assert factors.derived_r410a_gwp(gwps) == Decimal("1923.5")

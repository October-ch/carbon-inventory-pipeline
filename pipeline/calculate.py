"""calculate：以 Python Decimal 計算排放量，寫入 inventory_result（逐筆、逐氣體）。

公式（單位 kgCO2e）：
- 外購電力：kWh × EF（kgCO2e/kWh），scope 2
- 燃料：TJ = 公升 × NCV(kcal/L) × 4.1868e-9
        各氣體 kg = TJ × EF(kg/TJ)
        CO2e = CO2 × 1 + CH4 × GWP_CH4(石化) + N2O × GWP_N2O，scope 1，每個氣體一列
- 冷媒：補充量 kg × GWP（R-410A 推導值），scope 1
- 差旅：pkm × EF（kgCO2e/pkm），scope 3

缺係數或熱值（空值）→ 不計算，記 error factor_missing 並排除；run 狀態變成 incomplete。
每列結果都帶 record_id 與 factor_id／版本，可追溯回原始資料與係數來源。
"""
from decimal import Decimal

from .config import (EXPECTED_UNIT, FUEL_GAS_GWP_KEY, FUEL_SOURCE_TYPES, KCAL_TO_TJ,
                     to_decimal)
from .db import exclude, log, query
from .factors import factor_table, gwp_table, heating_value


def calc_simple(qty, ef):
    """單一係數：活動量 × 係數（kgCO2e）。"""
    return qty * ef


def calc_fuel(liters, ncv_kcal_per_l, ef_by_gas, gwps):
    """燃料燃燒。回傳 {gas: {"tj", "gas_kg", "gwp", "co2e_kg"}}。

    liters：公升；ncv_kcal_per_l：低位熱值；ef_by_gas：{"CO2": kg/TJ, "CH4": ..., "N2O": ...}；
    gwps：GWP 表（CH4 使用 CH4_fossil）。
    """
    tj = liters * ncv_kcal_per_l * KCAL_TO_TJ
    out = {}
    for gas in ("CO2", "CH4", "N2O"):
        gas_kg = tj * ef_by_gas[gas]
        g = gwps[FUEL_GAS_GWP_KEY[gas]]
        out[gas] = {"tj": tj, "gas_kg": gas_kg, "gwp": g, "co2e_kg": gas_kg * g}
    return out


def _missing(conn, rid, factor_id, detail):
    log(conn, rid, "C-FACTOR", "factor_missing", "error", "excluded", f"{factor_id}：{detail}")
    exclude(conn, rid, "factor_missing")


def calculate_all(conn, fuel_map):
    """計算所有 status='ok' 的資料。回傳 (results, n_missing_factor)。

    results 為 list[dict]，co2e_kg 為 Decimal（供對帳與底稿使用，不經浮點累加）。
    """
    ftab = factor_table(conn)
    gwps = gwp_table(conn)
    results, n_missing = [], 0

    for row in query(conn, "calc_input"):
        rid = row["record_id"]
        qty = to_decimal(row["quantity_std"])
        if row["source_id"] is None:
            log(conn, rid, "C-SOURCE", "source_unmapped", "error", "excluded",
                f"{row['site_code']} {row['category']}/{row['item']} 沒有排放源設定")
            exclude(conn, rid, "source_unmapped")
            continue
        stype, fid = row["source_type"], row["factor_id"]
        expected = EXPECTED_UNIT.get(stype)
        if expected and row["unit_std"] != expected:
            log(conn, rid, "C-UNIT", "unit_mismatch", "error", "excluded",
                f"單位 {row['unit_std']} 與 {stype} 預期單位 {expected} 不符")
            exclude(conn, rid, "unit_mismatch")
            continue

        factors = ftab.get(fid)
        if not factors:
            _missing(conn, rid, fid, "係數表中不存在")
            n_missing += 1
            continue
        version = next(iter(factors.values()))["version"]
        base = dict(record_id=rid, site_code=row["site_code"], period_month=row["period_month"],
                    scope=row["scope"], category=row["category"], item=row["item"],
                    activity_qty_std=qty, unit_std=row["unit_std"], factor_id=fid, factor_version=version)

        if stype in FUEL_SOURCE_TYPES:
            fuel = fuel_map.get(row["item"], row["item"])
            year = int(row["period_month"][:4])
            ncv, _ = heating_value(conn, fuel, year)
            efs = {g: factors.get(g, {}).get("ef_value") for g in ("CO2", "CH4", "N2O")}
            if ncv is None:
                _missing(conn, rid, fid, f"{fuel} {year} 年低位熱值未填")
                n_missing += 1
                continue
            if any(v is None for v in efs.values()):
                _missing(conn, rid, fid, "燃料係數（CO2/CH4/N2O）不完整")
                n_missing += 1
                continue
            for gas, c in calc_fuel(qty, ncv, efs, gwps).items():
                note = (f"{qty} L × NCV {ncv} kcal/L × 4.1868e-9 = {c['tj']} TJ；"
                        f"× {efs[gas]} kg/TJ = {c['gas_kg']} kg {gas}；× GWP {c['gwp']}")
                results.append({**base, "factor_version": factors[gas]["version"],
                                "gas": gas, "co2e_kg": c["co2e_kg"], "calc_note": note})
        else:
            f = factors.get("CO2e")
            if f is None or f["ef_value"] is None:
                _missing(conn, rid, fid, "係數值空白（pending）")
                n_missing += 1
                continue
            co2e = calc_simple(qty, f["ef_value"])
            note = f"{qty} {row['unit_std']} × {f['ef_value']} {f['ef_unit']}"
            results.append({**base, "factor_version": f["version"],
                            "gas": "CO2e", "co2e_kg": co2e, "calc_note": note})

    conn.executemany(
        "INSERT INTO inventory_result (result_id, record_id, site_code, period_month, scope, category, item, "
        "gas, activity_qty_std, factor_id, factor_version, co2e_kg, calc_note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(f"{r['record_id']}-{r['gas']}", r["record_id"], r["site_code"], r["period_month"], r["scope"],
          r["category"], r["item"], r["gas"], float(r["activity_qty_std"]), r["factor_id"],
          r["factor_version"], float(r["co2e_kg"]), r["calc_note"]) for r in results])
    return results, n_missing


def python_totals_by_scope(results):
    """以 Decimal 依 scope 加總（對帳的 Python 端）。"""
    totals = {}
    for r in results:
        totals[r["scope"]] = totals.get(r["scope"], Decimal(0)) + r["co2e_kg"]
    return totals

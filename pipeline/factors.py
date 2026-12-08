"""factors：載入係數設定（config/*.csv）到資料庫、選用係數版本，並提供計算用的查詢。

- emission_factors：排放係數，每個氣體 × 版本一列，主鍵 (factor_id, gas, version)，保留歷史版本不覆蓋。
- factor_selection：本次執行選用的唯一版本，主鍵 (factor_id, gas)。
- run_factor_snapshot：記錄每次 run 實際採用的係數快照，供可追溯稽核與版本比較。
- heating_values：低位熱值（kcal/L），目前留空待使用者填入。
- gwp：全球暖化潛勢（IPCC AR5）。
- emission_sources：據點 × 項目 → scope、排放源類型、係數。

數值一律以原始字串保存，計算時才轉 Decimal；空字串代表「缺值」，不會被當成 0。
"""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .config import CONFIG_DIR, read_csv, to_decimal


def _blank_to_none(v):
    v = (v or "").strip()
    return v or None


def _parse_is_active(row):
    """解析 CSV 的 is_active 欄；無此欄或空白時預設為 1（相容舊版設定檔與測試 fixture）。"""
    if "is_active" not in row or row["is_active"] is None or str(row["is_active"]).strip() == "":
        return 1
    raw = str(row["is_active"]).strip()
    if raw not in ("0", "1"):
        raise ValueError(f"係數 {row.get('factor_id')} ({row.get('gas')}) 的 is_active 非法：{raw!r}（須為 0 或 1）")
    return int(raw)


def select_factors(conn, factor_overrides=None):
    """依預設 active 規則與覆寫參數選出本次使用的係數版本，寫入 factor_selection。

    規則：
    - 預設每個 (factor_id, gas) 必須恰好有 1 列 is_active=1；0 或 >1 列皆拋出 ValueError。
    - factor_overrides: {factor_id: version}，套用到該 factor_id 下所有氣體；係數或版本不存在拋出 ValueError。
    """
    overrides = dict(factor_overrides or {})
    by_fg = defaultdict(list)
    gases_by_fid = defaultdict(set)
    for r in conn.execute("SELECT factor_id, gas, version, is_active FROM emission_factors ORDER BY factor_id, gas, version"):
        by_fg[(r["factor_id"], r["gas"])].append((r["version"], r["is_active"]))
        gases_by_fid[r["factor_id"]].add(r["gas"])

    selected = {}
    for (fid, gas), entries in sorted(by_fg.items()):
        active_vers = [ver for ver, act in entries if act == 1]
        if len(active_vers) != 1:
            raise ValueError(
                f"係數 ({fid}, {gas}) 的 is_active=1 列數為 {len(active_vers)}，預設必須恰好為 1 列"
            )
        selected[(fid, gas)] = active_vers[0]

    for fid, target_ver in overrides.items():
        if fid not in gases_by_fid:
            raise ValueError(f"覆寫指定的 factor_id「{fid}」不存在於係數表")
        for gas in sorted(gases_by_fid[fid]):
            available = {ver for ver, _ in by_fg[(fid, gas)]}
            if target_ver not in available:
                raise ValueError(
                    f"係數 {fid}（氣體 {gas}）不存在版本「{target_ver}」（可用版本：{sorted(available)}）"
                )
            selected[(fid, gas)] = target_ver

    conn.execute("DELETE FROM factor_selection")
    conn.executemany(
        "INSERT INTO factor_selection (factor_id, gas, version) VALUES (?, ?, ?)",
        [(fid, gas, ver) for (fid, gas), ver in sorted(selected.items())],
    )
    return selected


def record_factor_snapshot(conn, run_id):
    """將本次選用的係數寫入 run_factor_snapshot（須在 run_metadata 寫入後呼叫）。"""
    conn.execute(
        """
        INSERT INTO run_factor_snapshot
            (run_id, factor_id, gas, version, ef_value, ef_unit, activity_unit, status, source_doc)
        SELECT ?, ef.factor_id, ef.gas, ef.version, ef.ef_value, ef.ef_unit, ef.activity_unit,
               ef.status, ef.source_doc
        FROM emission_factors ef
        JOIN factor_selection fs
          ON fs.factor_id = ef.factor_id AND fs.gas = ef.gas AND fs.version = ef.version
        ORDER BY ef.factor_id, ef.gas
        """,
        (run_id,),
    )


def load_config(conn, config_dir=CONFIG_DIR, heating_values_path=None,
                emission_factors_path=None, factor_overrides=None):
    """把 config 目錄下的設定載入 DB，並建立 factor_selection。"""
    config_dir = Path(config_dir)
    ef_path = Path(emission_factors_path) if emission_factors_path else (config_dir / "emission_factors.csv")
    efs = read_csv(ef_path)
    seen_keys = set()
    ef_tuples = []
    for r in efs:
        ver = r.get("version") or ""
        key = (r["factor_id"], r["gas"], ver)
        if key in seen_keys:
            raise ValueError(f"係數表存在重複主鍵 (factor_id, gas, version)：{key}")
        seen_keys.add(key)
        ef_tuples.append((
            r["factor_id"], r["gas"], _blank_to_none(r["ef_value"]), r["ef_unit"], r["activity_unit"],
            r["source_org"], r["source_doc"], r["data_year"], r["announce_year"], ver,
            r["factor_basis"], r["status"], r["note"], _parse_is_active(r),
        ))

    conn.executemany(
        "INSERT INTO emission_factors (factor_id, gas, ef_value, ef_unit, activity_unit, source_org, "
        "source_doc, data_year, announce_year, version, factor_basis, status, note, is_active) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ef_tuples,
    )
    select_factors(conn, factor_overrides=factor_overrides)

    hv_path = heating_values_path or (config_dir / "heating_values.csv")
    conn.executemany(
        "INSERT INTO heating_values (fuel, year, ncv_kcal_per_l, source, status) VALUES (?,?,?,?,?)",
        [(r["fuel"], int(r["year"]), _blank_to_none(r["ncv_kcal_per_l"]), r["source"], r["status"])
         for r in read_csv(hv_path)],
    )

    conn.executemany(
        "INSERT INTO gwp (gas, gwp, source, note, status) VALUES (?,?,?,?,?)",
        [(r["gas"], r["gwp"], r["source"], r["note"], r["status"]) for r in read_csv(config_dir / "gwp.csv")],
    )

    conn.executemany(
        "INSERT INTO emission_sources (source_id, site_code, category, item, scope, source_type, "
        "factor_id, expected_frequency) VALUES (?,?,?,?,?,?,?,?)",
        [(r["source_id"], r["site_code"], r["category"], r["item"], int(r["scope"]), r["source_type"],
          r["factor_id"], r["expected_frequency"]) for r in read_csv(config_dir / "emission_sources.csv")],
    )

    return {r["item"]: r["fuel"] for r in read_csv(config_dir / "item_fuel_map.csv")}


def factor_table(conn):
    """回傳 {factor_id: {gas: row_dict}}，只回傳 factor_selection 選中的列；ef_value 已轉 Decimal。"""
    table = {}
    sql = (
        "SELECT ef.* FROM emission_factors ef "
        "JOIN factor_selection fs "
        "  ON fs.factor_id = ef.factor_id AND fs.gas = ef.gas AND fs.version = ef.version "
        "ORDER BY ef.factor_id, ef.gas"
    )
    for r in conn.execute(sql):
        d = dict(r)
        d["ef_value"] = to_decimal(d["ef_value"])
        table.setdefault(d["factor_id"], {})[d["gas"]] = d
    return table


def heating_value(conn, fuel, year):
    """回傳 (ncv Decimal 或 None, status)。找不到該燃料／年度時回傳 (None, 'missing')。"""
    r = conn.execute("SELECT ncv_kcal_per_l, status FROM heating_values WHERE fuel = ? AND year = ?",
                     (fuel, year)).fetchone()
    if r is None:
        return None, "missing"
    return to_decimal(r["ncv_kcal_per_l"]), r["status"]


def gwp_table(conn):
    """回傳 {gas: Decimal GWP}。"""
    return {r["gas"]: Decimal(r["gwp"]) for r in conn.execute("SELECT gas, gwp FROM gwp")}


def derived_r410a_gwp(gwps):
    """R-410A 推導值：0.5 × GWP(HFC-32) + 0.5 × GWP(HFC-125)（假設各 50% 質量）。用於一致性檢查。"""
    return Decimal("0.5") * gwps["HFC-32"] + Decimal("0.5") * gwps["HFC-125"]

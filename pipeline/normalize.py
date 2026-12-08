"""normalize：把原始文字標準化成可計算的欄位，結果寫入 activity_clean。

處理三件事（每一個自動修正都會在 validation_log 留下 info 紀錄）：
1. 據點：site_name 比對標準名稱與別名（忽略大小寫與空白）→ site_code。
2. 日期：接受五種格式，統一成 YYYY-MM-01。
3. 單位：外購電力的 MWh × 1000 → kWh。

無法處理的資料（據點對不到、日期無法解析、數量不是數字）記 error 並 excluded。
空白數量不在這裡處理，留給 validate 的 R-MISSING。
"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from .config import MWH_TO_KWH
from .db import exclude, log

_STD_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_YMD_DASH = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_YMD_SLASH = re.compile(r"^(\d{1,4})/(\d{1,2})/(\d{1,2})$")   # YYYY/M/D 或民國 YYY/MM/DD
_Y_DOT_M = re.compile(r"^(\d{4})\.(\d{1,2})$")                  # YYYY.MM
_M_SLASH_Y = re.compile(r"^(\d{1,2})/(\d{4})$")                 # MM/YYYY


def _key(text):
    """比對用的鍵：去除所有空白並轉小寫。"""
    return re.sub(r"\s+", "", text or "").lower()


def parse_period(text):
    """解析日期字串，回傳 (period_month, is_standard)。

    period_month 為 'YYYY-MM-01'，無法解析時為 None。
    is_standard 表示原始字串是否已是標準的 YYYY-MM-DD。
    支援：YYYY-MM-DD、YYYY/M/D、民國 YYY/MM/DD（年 < 200 則 +1911）、YYYY.MM、MM/YYYY。
    """
    s = (text or "").strip()
    y = m = d = None
    if m_ := _YMD_DASH.match(s):
        y, m, d = map(int, m_.groups())
    elif m_ := _YMD_SLASH.match(s):
        y, m, d = map(int, m_.groups())
        if y < 200:          # 民國年
            y += 1911
    elif m_ := _Y_DOT_M.match(s):
        y, m = map(int, m_.groups()); d = 1
    elif m_ := _M_SLASH_Y.match(s):
        m, y = map(int, m_.groups()); d = 1
    else:
        return None, False
    try:
        date(y, m, d)        # 檢查是否為合法日期（例如 13 月會失敗）
    except ValueError:
        return None, False
    return f"{y:04d}-{m:02d}-01", bool(_STD_DATE.match(s))


def build_site_lookup(conn):
    """建立 {比對鍵: (site_code, 標準名稱)}，包含標準名稱與所有別名。"""
    lookup = {}
    names = {r["site_code"]: r["site_name"] for r in conn.execute("SELECT site_code, site_name FROM sites")}
    for code, name in names.items():
        lookup[_key(name)] = (code, name)
    for r in conn.execute("SELECT alias, site_code FROM site_alias"):
        lookup.setdefault(_key(r["alias"]), (r["site_code"], names[r["site_code"]]))
    return lookup


def normalize_site(raw_name, lookup):
    """回傳 (site_code, standard_name, is_standard)；對不到時 site_code 為 None。"""
    hit = lookup.get(_key(raw_name))
    if hit is None:
        return None, None, False
    code, std_name = hit
    return code, std_name, (raw_name or "").strip() == std_name


def parse_quantity(text):
    """數量字串 → Decimal。空白回傳 (None, True)；非數字回傳 (None, False)。"""
    s = (text or "").strip()
    if s == "":
        return None, True
    try:
        value = Decimal(s)
    except InvalidOperation:
        return None, False
    if not value.is_finite():
        return None, False
    return value, True


def convert_unit(item, qty, unit):
    """單位標準化。外購電力的 MWh → kWh（×1000）。回傳 (qty_std, unit_std, converted)。"""
    u = (unit or "").strip()
    if item == "外購電力" and u.lower() == "mwh":
        return (qty * MWH_TO_KWH if qty is not None else None), "kWh", True
    if u.lower() == "kwh":
        u = "kWh"
    return qty, u, False


def normalize_all(conn):
    """逐筆標準化 activity_raw，寫入 activity_clean（初始 status='ok'），並記錄 validation_log。"""
    lookup = build_site_lookup(conn)
    raws = conn.execute("SELECT * FROM activity_raw ORDER BY record_id").fetchall()
    for r in raws:
        rid = r["record_id"]
        errors = []     # (rule_id, error_type, detail)，依序第一個決定 exclude_reason
        infos = []

        code, std_name, is_std = normalize_site(r["site_name"], lookup)
        if code is None:
            errors.append(("N-SITE", "site_unmatched", f"據點「{r['site_name']}」無法對應主檔或別名"))
        elif not is_std:
            infos.append(("N-SITE", "site_alias_normalized", f"「{r['site_name']}」→ {code}（{std_name}）"))

        period, is_std_date = parse_period(r["period"])
        if period is None:
            errors.append(("N-DATE", "date_unparseable", f"日期「{r['period']}」無法解析"))
        elif not is_std_date:
            infos.append(("N-DATE", "date_format", f"「{r['period']}」→ {period}"))

        qty, qty_ok = parse_quantity(r["quantity"])
        if not qty_ok:
            errors.append(("N-QTY", "quantity_unparseable", f"數量「{r['quantity']}」不是數字"))

        qty_std, unit_std, converted = convert_unit((r["item"] or "").strip(), qty, r["unit"])
        if converted:
            infos.append(("N-UNIT", "unit_mwh_convertible", f"{r['quantity']} MWh → {qty_std} kWh"))

        conn.execute(
            "INSERT INTO activity_clean (record_id, site_code, period_month, category, item, "
            "quantity_std, unit_std, status, exclude_reason) VALUES (?,?,?,?,?,?,?,'ok',NULL)",
            (rid, code, period, (r["category"] or "").strip(), (r["item"] or "").strip(),
             float(qty_std) if qty_std is not None else None, unit_std),
        )
        for rule_id, etype, detail in infos:
            log(conn, rid, rule_id, etype, "info", "auto_fixed", detail)
        for rule_id, etype, detail in errors:
            log(conn, rid, rule_id, etype, "error", "excluded", detail)
            exclude(conn, rid, etype)
    return len(raws)

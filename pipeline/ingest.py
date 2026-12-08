"""ingest：把原始 CSV 原樣載入資料庫。

- activity_raw：每個欄位都以 TEXT 原樣保存，不做任何清洗，永不覆蓋或刪除。
  之後所有修正都寫到 activity_clean，原始值隨時可回查（可追溯性）。
- sites / site_alias：據點主檔與別名，供 normalize 比對。
"""
import hashlib
from pathlib import Path

from .config import read_csv
from .db import now_iso

RAW_COLUMNS = ["record_id", "site_name", "period", "category", "item",
               "quantity", "unit", "voucher_no", "remark"]


def file_sha256(path):
    """計算檔案 sha256（寫入 run_metadata，證明這次跑的是哪一份輸入）。"""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_raw(conn, csv_path):
    """將 activity_raw.csv（utf-8-sig）原樣寫入 activity_raw，回傳筆數。"""
    rows = read_csv(csv_path)
    missing = [c for c in RAW_COLUMNS if rows and c not in rows[0]]
    if missing:
        raise ValueError(f"原始 CSV 缺少欄位：{missing}")
    loaded_at = now_iso()
    source_file = Path(csv_path).name
    conn.executemany(
        "INSERT INTO activity_raw (record_id, site_name, period, category, item, quantity, unit, "
        "voucher_no, remark, source_file, loaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [tuple(r[c] for c in RAW_COLUMNS) + (source_file, loaded_at) for r in rows],
    )
    return len(rows)


def load_sites(conn, sites_path):
    """載入據點主檔與別名（alias_1、alias_2）。"""
    rows = read_csv(sites_path)
    conn.executemany("INSERT INTO sites (site_code, site_name) VALUES (?, ?)",
                     [(r["site_code"], r["site_name"]) for r in rows])
    aliases = []
    for r in rows:
        for col in ("alias_1", "alias_2"):
            if r.get(col, "").strip():
                aliases.append((r[col].strip(), r["site_code"]))
    conn.executemany("INSERT INTO site_alias (alias, site_code) VALUES (?, ?)", aliases)
    return len(rows)

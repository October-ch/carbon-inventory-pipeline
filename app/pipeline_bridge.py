"""pipeline_bridge：串接碳盤查資料管線（pipeline/）與既有底稿報告系統（inventory.py）。

注意：本模組不依賴 streamlit，可在純管線虛擬環境中直接匯入與單元測試。
"""
import csv
import sys
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent
ROOT = _APP_DIR.parent
for _p in (str(ROOT), str(_APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import inventory
from pipeline.run import run_pipeline
DEFAULT_RAW = ROOT / "data/sim_raw/activity_raw.csv"
DEFAULT_OUT = ROOT / "reports"


def load_worksheet_rows(path) -> list[dict]:
    """讀 standard_worksheet.csv，只保留 inventory.FIELDS 欄位、全部轉 str，呼叫 inventory.validate_rows；
    檔案不存在 → FileNotFoundError；欄位缺少 → ValueError(列出缺少欄位)。"""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"找不到標準底稿檔案：{target}")

    with target.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        missing = [f for f in inventory.FIELDS if f not in fieldnames]
        if missing:
            raise ValueError(f"標準底稿缺少必要欄位：{', '.join(missing)}")
        rows = [
            {field: ("" if raw_row.get(field) is None else str(raw_row[field])) for field in inventory.FIELDS}
            for raw_row in reader
        ]

    inventory.validate_rows(rows)
    return rows


def run_and_load(raw_path=DEFAULT_RAW, out_dir=DEFAULT_OUT, db_path=None, review_path=None) -> dict:
    """呼叫 pipeline.run.run_pipeline，回傳管線執行摘要與可直接載入報告的底稿列。"""
    raw_path = Path(raw_path)
    out_dir = Path(out_dir)
    actual_db = Path(db_path) if db_path is not None else (out_dir / "pipeline.db")

    summary = run_pipeline(
        raw_path=raw_path,
        db_path=actual_db,
        out_dir=out_dir,
        review_path=review_path,
    )
    worksheet_path = out_dir / "standard_worksheet.csv"
    excel_recon_path = out_dir / "reconciliation_workbook.xlsx"
    rows = load_worksheet_rows(worksheet_path)

    return {
        "rows": rows,
        "meta": summary["meta"],
        "recon_rows": summary["recon_rows"],
        "eval_result": summary["eval_result"],
        "review_summary": summary["review_summary"],
        "worksheet_path": worksheet_path,
        "excel_recon_path": excel_recon_path,
    }

"""資料庫工具：建立連線、執行 sql/ 內的 .sql 檔、寫入檢核紀錄。

設計重點：SQL 寫在 sql/*.sql 檔案裡，由這裡讀檔執行，
讓 SQL 能被單獨閱讀、審查與測試，而不是散落在 Python 字串中。
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import QUERY_DIR, SQL_DIR


def connect(db_path, fresh=False):
    """開啟 SQLite 連線並啟用外鍵。fresh=True 時先刪除舊檔，確保每次從零重建（冪等）。"""
    db_path = Path(db_path)
    if fresh and db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def run_script(conn, filename):
    """執行 sql/ 目錄下的整份腳本（例如 schema.sql、views.sql）。"""
    conn.executescript((SQL_DIR / filename).read_text(encoding="utf-8"))


def query(conn, name, params=None):
    """執行 sql/queries/<name>.sql 並回傳 list[dict]。"""
    sql = (QUERY_DIR / f"{name}.sql").read_text(encoding="utf-8")
    return [dict(r) for r in conn.execute(sql, params or {})]


def now_iso():
    """目前 UTC 時間（只寫入 DB，不寫入報表，以維持報表冪等）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(conn, record_id, rule_id, error_type, severity, action, detail):
    """寫入一筆 validation_log。"""
    conn.execute(
        "INSERT INTO validation_log (record_id, rule_id, error_type, severity, action, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (record_id, rule_id, error_type, severity, action, detail, now_iso()),
    )


def exclude(conn, record_id, reason):
    """把一筆資料標為 excluded。exclude_reason 只在第一次排除時寫入（第一個 error 決定原因）。"""
    conn.execute(
        "UPDATE activity_clean SET status = 'excluded', "
        "exclude_reason = COALESCE(exclude_reason, ?) WHERE record_id = ?",
        (reason, record_id),
    )

"""review：人工覆核決策載入與套用（在 validate 之後、calculate 之前執行）。

設計原則：
- 永不修改 activity_raw（全域不變量 I2 / A3）。
- 絕不讀取 injected_errors_key.csv（全域不變量 I3 / A5）。
- 所有決策（包含被拒絕者）皆寫入 review_decision 資料表，並在 validation_log 留下 H-REVIEW 稽核軌跡。
- 修正或恢復入帳的資料不再重跑 R-MAG，避免人工已確認數值被統計門檻二次排除。
"""
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import normalize
from .db import log

DECISION_COLUMNS = [
    "decision_id",
    "record_id",
    "error_type",
    "decision",
    "corrected_quantity",
    "corrected_unit",
    "reason",
    "reviewer",
    "decided_at",
]

VALID_DECISIONS = ("accept_exclusion", "correct", "reinstate")
CORRECTABLE_ERRORS = {
    "missing_value",
    "negative_value",
    "quantity_unparseable",
    "unit_magnitude_suspect",
    "outlier",
}
REINSTATABLE_ERRORS = {"outlier", "unit_magnitude_suspect"}


def _fmt_plain(dec_val):
    return format(Decimal(dec_val).normalize(), "f")


def load_decisions(path) -> list[dict]:
    """讀取人工覆核 CSV（支援 UTF-8 BOM）。

    - 檔案不存在（或 path 為 None）→ 回傳 []。
    - 格式錯誤（缺欄位、非法 decision、缺 reason/reviewer/decided_at、
      correct 缺值或非有限數字或負數、decision_id 空白或重複）→ ValueError（含 decision_id 與原因）。
    """
    if path is None:
        return []
    p = Path(path)
    if not p.exists():
        return []

    with open(p, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        missing = [c for c in DECISION_COLUMNS if c not in fieldnames]
        if missing:
            raise ValueError(f"decision_id=N/A：覆核檔缺少必要欄位：{', '.join(missing)}")
        raw_rows = list(reader)

    decisions = []
    seen_ids = set()
    for idx, r in enumerate(raw_rows, start=1):
        did = (r.get("decision_id") or "").strip()
        if not did:
            raise ValueError(f"第 {idx} 列（decision_id 空白）：decision_id 必填")
        if did in seen_ids:
            raise ValueError(f"{did}：decision_id 重複")
        seen_ids.add(did)

        dec = (r.get("decision") or "").strip()
        if dec not in VALID_DECISIONS:
            raise ValueError(f"{did}：非法 decision「{dec}」，允許值為 {list(VALID_DECISIONS)}")

        for req_col in ("reason", "reviewer", "decided_at"):
            if not (r.get(req_col) or "").strip():
                raise ValueError(f"{did}：欄位 {req_col} 必填且不可為空白")

        cq_raw = (r.get("corrected_quantity") or "").strip()
        if dec == "correct":
            if cq_raw == "":
                raise ValueError(f"{did}：decision=correct 時 corrected_quantity 必填")
            try:
                cq_dec = Decimal(cq_raw)
            except InvalidOperation:
                raise ValueError(f"{did}：corrected_quantity「{cq_raw}」不是有效數字")
            if not cq_dec.is_finite():
                raise ValueError(f"{did}：corrected_quantity「{cq_raw}」不可為 NaN 或無限大")
            if cq_dec < 0:
                raise ValueError(f"{did}：corrected_quantity「{cq_raw}」不可為負數")

        decisions.append({col: (r.get(col) or "").strip() for col in DECISION_COLUMNS})

    return decisions


def apply_decisions(conn, decisions) -> dict:
    """套用人工覆核決策，回傳 {"applied": int, "rejected": int, "by_decision": {decision: int}}。"""
    by_decision = {d: 0 for d in VALID_DECISIONS}
    applied = 0
    rejected = 0

    for d in decisions:
        did = d["decision_id"]
        rid = d["record_id"]
        etype = d["error_type"]
        dec = d["decision"]
        cq_str = d["corrected_quantity"]
        cu_str = d["corrected_unit"]
        reason = d["reason"]
        reviewer = d["reviewer"]
        decided_at = d["decided_at"]

        raw_row = (
            conn.execute("SELECT * FROM activity_raw WHERE record_id = ?", (rid,)).fetchone()
            if rid else None
        )
        clean_row = (
            conn.execute("SELECT * FROM activity_clean WHERE record_id = ?", (rid,)).fetchone()
            if rid else None
        )
        orig_qty = raw_row["quantity"] if raw_row is not None else None
        log_rid = rid if raw_row is not None else None

        reject_reason = None
        if clean_row is None:
            reject_reason = f"找不到紀錄「{rid}」"
        elif clean_row["status"] != "excluded":
            reject_reason = f"紀錄 {rid} 目前狀態為 {clean_row['status']}，非 excluded"
        else:
            err_logs = conn.execute(
                "SELECT log_id, error_type, review_status FROM validation_log "
                "WHERE record_id = ? AND severity = 'error' ORDER BY log_id",
                (rid,),
            ).fetchall()
            matching = [l for l in err_logs if l["error_type"] == etype]
            if not matching:
                reject_reason = f"紀錄 {rid} 無 (error_type={etype}, severity='error') 檢核紀錄"
            elif all(l["review_status"] != "open" for l in matching):
                reject_reason = f"紀錄 {rid} 的 {etype} 檢核紀錄已覆核（{matching[0]['review_status']}）"
            else:
                all_err_types = {l["error_type"] for l in err_logs}
                if dec == "correct" and not (all_err_types <= CORRECTABLE_ERRORS):
                    disallowed = sorted(all_err_types - CORRECTABLE_ERRORS)
                    reject_reason = f"紀錄 {rid} 含不可修正之錯誤類型 {disallowed}，僅允許 accept_exclusion"
                elif dec == "reinstate" and not (all_err_types <= REINSTATABLE_ERRORS):
                    disallowed = sorted(all_err_types - REINSTATABLE_ERRORS)
                    reject_reason = f"紀錄 {rid} 含不可恢復之錯誤類型 {disallowed}，不可執行 reinstate"

        if reject_reason is not None:
            log(conn, log_rid, "H-REVIEW", "review_rejected", "warn", "flagged", f"{did}：{reject_reason}")
            conn.execute(
                "INSERT INTO review_decision (decision_id, record_id, error_type, decision, "
                "original_quantity, corrected_quantity, corrected_unit, reason, reviewer, decided_at, "
                "applied, reject_reason) VALUES (?,?,?,?,?,?,?,?,?,?,0,?)",
                (did, rid or None, etype or None, dec, orig_qty, cq_str or None, cu_str or None,
                 reason, reviewer, decided_at, reject_reason),
            )
            rejected += 1
            continue

        orig_val_label = (raw_row["quantity"] or "").strip() or "（空白）"
        orig_unit_label = (raw_row["unit"] or "").strip()
        orig_disp = f"{orig_val_label} {orig_unit_label}".strip()

        if dec == "accept_exclusion":
            conn.execute(
                "UPDATE validation_log SET review_status = 'accepted' "
                "WHERE record_id = ? AND error_type = ? AND severity = 'error'",
                (rid, etype),
            )
        elif dec == "correct":
            cq_dec = Decimal(cq_str)
            target_unit = cu_str if cu_str else (clean_row["unit_std"] or "")
            qty_std, unit_std, _ = normalize.convert_unit(clean_row["item"], cq_dec, target_unit)
            conn.execute(
                "UPDATE activity_clean SET quantity_std = ?, unit_std = ?, status = 'ok', exclude_reason = NULL "
                "WHERE record_id = ?",
                (float(qty_std), unit_std, rid),
            )
            conn.execute(
                "UPDATE validation_log SET review_status = 'corrected' "
                "WHERE record_id = ? AND severity = 'error'",
                (rid,),
            )
            corr_disp = f"{_fmt_plain(qty_std)} {unit_std}".strip()
            log(
                conn,
                rid,
                "H-REVIEW",
                "manual_correction",
                "info",
                "manual_fixed",
                f"原值 {orig_disp} → 修正值 {corr_disp}｜{reason}｜{reviewer}",
            )
        elif dec == "reinstate":
            conn.execute(
                "UPDATE activity_clean SET status = 'ok', exclude_reason = NULL WHERE record_id = ?",
                (rid,),
            )
            conn.execute(
                "UPDATE validation_log SET review_status = 'reinstated' "
                "WHERE record_id = ? AND severity = 'error'",
                (rid,),
            )
            log(
                conn,
                rid,
                "H-REVIEW",
                "manual_reinstate",
                "info",
                "manual_fixed",
                f"原值 {orig_disp} 恢復入帳｜{reason}｜{reviewer}",
            )

        conn.execute(
            "INSERT INTO review_decision (decision_id, record_id, error_type, decision, "
            "original_quantity, corrected_quantity, corrected_unit, reason, reviewer, decided_at, "
            "applied, reject_reason) VALUES (?,?,?,?,?,?,?,?,?,?,1,NULL)",
            (did, rid, etype, dec, orig_qty, cq_str or None, cu_str or None,
             reason, reviewer, decided_at),
        )
        applied += 1
        by_decision[dec] += 1

    return {"applied": applied, "rejected": rejected, "by_decision": by_decision}

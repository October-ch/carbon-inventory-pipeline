"""Streamlit app: linked simulation workpapers and inventory report."""
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _APP_DIR.parent
for _p in (str(_PROJECT_ROOT), str(_APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import pymupdf
except ImportError:
    pymupdf = None
import streamlit as st
import streamlit.components.v1 as components

from inventory import ROOT, apply_edit, build_payload, csv_bytes, load_rows
from workflow_ui import initialize_workflow, render_input, render_editor, render_output
from pdf_preview import render_pdf

PDF_PATH = ROOT / "data" / "reference" / "114年溫室氣體盤查報告書.pdf"
st.set_page_config(page_title="Carbon Inventory Workspace", page_icon="🌿", layout="wide", initial_sidebar_state="collapsed")

workspace = components.declare_component("carbon_audit_workspace", path=str(_APP_DIR / "components" / "audit_workspace"))

lang = st.sidebar.selectbox("Language / 語言", ["繁體中文", "English"], key="ui_language")
is_en = lang == "English"
language = "en" if is_en else "zh-TW"
st.session_state["language"] = language

st.markdown("""<style>
  .stApp {background:#f5f7f4;color:#203c30}
  .block-container {padding:2rem 2.5rem 1rem;max-width:1900px}
  h1,h2,h3 {color:#253f31}
  .app-heading {display:flex;justify-content:space-between;align-items:center;gap:20px;margin:0 0 20px}
  .app-brand {font-size:11px;font-weight:650;letter-spacing:2px;color:#6c8b77;margin-bottom:10px}
  .app-heading h1 {font-size:29px;letter-spacing:1px;line-height:1.4;padding:0;margin:0}
  .app-heading p {font-size:12px;color:#87948a;margin:9px 0 0}
  .project-tag {border:1px solid #dce5dd;background:#fff;border-radius:7px;padding:10px 15px;color:#5b7563;font-size:12px;white-space:nowrap}
  [data-testid="stTabs"] [data-baseweb="tab-list"] {gap:25px}
  [data-testid="stTabs"] [data-baseweb="tab"] {font-size:13px}
  [data-testid="stMetric"] {background:white;border:1px solid #e0e7df;border-radius:9px;padding:13px 18px}
  [data-testid="stMetricValue"] {font-size:23px}
  [data-testid="stMetricLabel"] {color:#799080;font-size:11px}
  @media(max-width:800px){.block-container{padding:1.3rem 1rem}.app-heading h1{font-size:23px}.project-tag{display:none}}
  </style>""" + ("<div class='app-heading'><div><div class='app-brand'>CARBON WORKSPACE / INVENTORY COLLABORATION</div><h1>Trace every figure back to its source.</h1><p>2025 inventory · simulated workpapers → emissions calculations → report traceability</p></div><div class='project-tag'>ClearSource Technology (fictional) · Demo data</div></div>" if is_en else "<div class='app-heading'><div><div class='app-brand'>CARBON WORKSPACE / 盤查協作工作台</div><h1>讓每一筆報告數字，都有跡可循。</h1><p>114 年度企業盤查 · 模擬底稿 → 排放量計算 → 報告數據追溯</p></div><div class='project-tag'>澄源科技（虛構） · 模擬資料</div></div>"), unsafe_allow_html=True)

if "inventory_rows" not in st.session_state:
    st.session_state.inventory_rows = load_rows()
    st.session_state.original_rows = load_rows()
    st.session_state.revision = 0
    st.session_state.audit_log = []
    st.session_state.selected_metric = "total"
    st.session_state.last_event_id = None
    st.session_state.workspace_epoch = 0

initialize_workflow(language)
payload = build_payload(st.session_state.inventory_rows, st.session_state.selected_metric, st.session_state.revision, st.session_state.report_narratives, st.session_state.source_info["filename"], language)
payload["error"] = st.session_state.pop("workspace_error", None)

overview = st.columns(4)
metric_labels = (["Demo total", "Category 1 · Direct", "Category 2 · Energy", "Category 3 · Transport"] if is_en else ["示範盤查總量", "類別 1 · 直接排放", "類別 2 · 輸入能源", "類別 3 · 部分運輸"])
for column, label, key in zip(overview, metric_labels, ["total", "cat:1", "cat:2", "cat:3"]):
    column.metric(label + " (tCO₂e)" if is_en else label + "（tCO₂e）", payload["metrics"][key]["value"])

tab_labels = (["Workpapers & report", "Data practice", "Excel import", "Report review", "PDF output", "Reference PDF", "Exports & revisions"] if is_en else ["底稿與報告連動", "資料模擬練習", "Excel 匯入", "報告編輯與覆核", "PDF 預覽與輸出", "原始 PDF 範本", "匯出與修訂紀錄"])
linked_tab, practice_tab, input_tab, editor_tab, output_tab, pdf_tab, data_tab = st.tabs(tab_labels)

with linked_tab:
    event = workspace(payload=payload, key=f"audit_workspace_{st.session_state.workspace_epoch}", default=None)
    if isinstance(event, dict) and event.get("event_id") and event["event_id"] != st.session_state.last_event_id:
        st.session_state.last_event_id = event["event_id"]
        if event.get("type") == "select" and event.get("metric_id") in payload["metrics"]:
            st.session_state.selected_metric = event["metric_id"]
        elif event.get("type") == "edit":
            try:
                updated, old_value = apply_edit(st.session_state.inventory_rows, event)
                st.session_state.inventory_rows = updated
                st.session_state.revision += 1
                st.session_state.reviewed_report = None
                st.session_state.audit_log.append({"revision": st.session_state.revision,
                    "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "row_id": event["row_id"], "field": event["field"], "old": old_value,
                    "new": str(event["value"])})
            except ValueError as exc:
                st.session_state.workspace_error = str(exc)
            st.rerun()
    st.caption("Use: select a blue report figure to trace its sources; switch workpapers to inspect linked rows; double-click activity data or a factor and press Enter to recalculate. Changes are session-only; download a snapshot to keep them." if is_en else "操作：點報告藍色數字查看來源；切換左側工作表查看跨表明細；雙擊活動量／係數後按 Enter 可重算。修改暫存於本工作階段，請至匯出頁下載留存。")

with practice_tab:
    from pipeline_bridge import run_and_load
    st.subheader("Data pipeline → Workpapers" if is_en else "資料管線 → 底稿")
    st.write(
        "Workflow: raw CSV → SQLite ingest & normalization → SQL/Python validation & human review → Decimal emissions calculation → standard workpapers & Excel reconciliation."
        if is_en else
        "資料管線流程：原始 CSV → SQLite 原樣載入與標準化 → SQL／Python 檢核與人工覆核 → Decimal 排放計算 → 標準底稿與 Excel 獨立對帳。"
    )
    if st.button("Run data pipeline" if is_en else "執行資料管線", key="btn_run_pipeline"):
        try:
            st.session_state["pipeline_result"] = run_and_load()
        except Exception as exc:
            st.error(f"Pipeline failed: {exc}" if is_en else f"管線執行失敗：{exc}")

    pres = st.session_state.get("pipeline_result")
    if pres:
        try:
            pmeta = pres["meta"]
            pcols = st.columns(5)
            pcols[0].metric("Run status" if is_en else "執行狀態", pmeta["status"])
            pcols[1].metric("Raw rows" if is_en else "原始筆數", pmeta["n_rows_raw"])
            pcols[2].metric("Valid (ok)" if is_en else "入帳筆數 (ok)", pmeta["n_ok"])
            pcols[3].metric("Excluded" if is_en else "排除筆數", pmeta["n_excluded"])
            pcols[4].metric("Missing factor" if is_en else "缺係數筆數", pmeta["n_missing_factor"])

            eval_res = pres.get("eval_result")
            if eval_res:
                det_rows = {r["error_type"]: r for r in eval_res.get("rows", [])}
                tot_row = det_rows.get("合計（不含設計上無法偵測）") or det_rows.get("合計（含設計上無法偵測）")
                det_str = f"{tot_row['detected']} / {tot_row['injected']} ({tot_row['detection_rate']})" if tot_row else "N/A"
                st.caption(
                    f"Detection summary: {det_str} · False positives: {eval_res['fp_count']} / {eval_res['n_flagged']}"
                    if is_en else
                    f"偵測率摘要：可偵測錯誤命中 {det_str}｜False positive：{eval_res['fp_count']} / {eval_res['n_flagged']}"
                )

            rev = pres.get("review_summary") or {"applied": 0, "rejected": 0, "by_decision": {}}
            by_d = rev.get("by_decision", {})
            st.caption(
                f"Review decisions: applied={rev['applied']} (accept={by_d.get('accept_exclusion', 0)}, correct={by_d.get('correct', 0)}, reinstate={by_d.get('reinstate', 0)}), rejected={rev['rejected']}"
                if is_en else
                f"覆核決策摘要：套用 {rev['applied']} 筆（接受排除 {by_d.get('accept_exclusion', 0)}、修正 {by_d.get('correct', 0)}、恢復 {by_d.get('reinstate', 0)}），拒絕 {rev['rejected']} 筆"
            )

            st.markdown("**Scope reconciliation (PASS / FAIL)**" if is_en else "**各 Scope 對帳結果（PASS / FAIL）**")
            st.dataframe([{**r, "scope": str(r["scope"])} for r in pres["recon_rows"]], hide_index=True, width="stretch")

            act_cols = st.columns(3)
            if act_cols[0].button("Load into workpapers & report" if is_en else "載入至底稿與報告", type="primary", key="btn_load_pipeline_rows"):
                st.session_state.inventory_rows = [dict(r) for r in pres["rows"]]
                st.session_state.original_rows = [dict(r) for r in pres["rows"]]
                st.session_state.revision = 0
                st.session_state.audit_log = []
                st.session_state.workspace_epoch += 1
                st.session_state.source_info = {"filename": "pipeline:standard_worksheet.csv", "version": pmeta["run_id"]}
                st.session_state.reviewed_report = None
                st.rerun()

            ws_path = pres["worksheet_path"]
            if ws_path.exists():
                act_cols[1].download_button(
                    "↓ standard_worksheet.csv",
                    ws_path.read_bytes(),
                    "standard_worksheet.csv",
                    "text/csv",
                    key="dl_pipeline_worksheet",
                )
            xlsx_path = pres["excel_recon_path"]
            if xlsx_path.exists():
                act_cols[2].download_button(
                    "↓ reconciliation_workbook.xlsx",
                    xlsx_path.read_bytes(),
                    "reconciliation_workbook.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="dl_pipeline_excel_recon",
                )
        except Exception as exc:
            st.error(f"Display / load error: {exc}" if is_en else f"顯示或載入失敗：{exc}")
    else:
        st.info(
            "Click 'Run data pipeline' above to validate raw data, generate workpapers, and load into the linked report."
            if is_en else
            "點擊上方「執行資料管線」以執行清洗、檢核、計算與對帳，完成後可一鍵載入至底稿與報告。"
        )

with input_tab:
    render_input(language)

with editor_tab:
    render_editor(payload, language)

with output_tab:
    render_output(language)


with pdf_tab:
    st.info("The reference is the Ministry of Economic Affairs 2025 GHG inventory report. The interactive demo follows its chapter structure and uses a fictional company and simulated data. The original PDF is unchanged and is not linked to the demo workpapers." if is_en else "範本為經濟部 114 年溫室氣體盤查報告書。互動草稿參照其章節編排，使用虛構企業與模擬數據。原始 PDF 保持原內容，其數字未綁定模擬底稿。")
    if PDF_PATH.exists():
        if pymupdf is not None:
            with pymupdf.open(PDF_PATH) as document:
                page_count = len(document)
        else:
            page_count = 35
        controls, preview = st.columns([1, 3])
        with controls:
            st.caption(f"{page_count} pages. Contents: page 2; emissions calculations: page 16; quantification methods: page 21." if is_en else f"共 {page_count} 頁。第 2 頁為目錄，第 16 頁起為排放量計算，第 21 頁起為量化方法。")
            st.download_button("Download reference PDF" if is_en else "下載原始 PDF", data=PDF_PATH.read_bytes(), file_name=PDF_PATH.name, mime="application/pdf")
        with preview:
            render_pdf(PDF_PATH.read_bytes(), "Reference PDF" if is_en else "原始 PDF 範本", language)
    else:
        st.warning(f"找不到範本 PDF，請將檔案放至：{PDF_PATH}")

with data_tab:
    st.subheader("Keep this inventory's data and traceability" if is_en else "保留這次盤查的資料與對應關係")
    st.caption("CSV contains the workpapers. JSON contains original and current values, figure mappings, and this session's revision log. These downloads are data snapshots; this prototype does not provide formal multi-user version control." if is_en else "CSV 保留工作底稿，JSON 同時保存初始值、目前值、數值對應及工作階段修訂紀錄。下載後可作為此原型的資料快照；本版未提供正式多人版本管理。")
    current = st.session_state.inventory_rows
    snapshot = {
        "schema_version": 1, "simulation": True, "inventory_year": 114,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "revision": st.session_state.revision, "original_rows": st.session_state.original_rows,
        "narratives": st.session_state.report_narratives, "source": st.session_state.source_info,
        "current_rows": current, "metrics": payload["metrics"], "audit_log": st.session_state.audit_log,
        "template": {"name": PDF_PATH.name, "sha256": hashlib.sha256(PDF_PATH.read_bytes()).hexdigest() if PDF_PATH.exists() else None},
    }
    downloads = st.columns(3)
    downloads[0].download_button("↓ Download workpaper CSV" if is_en else "↓ 下載計算底稿 CSV", csv_bytes(current), "2025_demo_inventory_workpaper.csv" if is_en else "114年_模擬盤查計算底稿.csv", "text/csv")
    downloads[1].download_button("↓ Download traceability snapshot JSON" if is_en else "↓ 下載資料與追溯快照 JSON", json.dumps(snapshot, ensure_ascii=False, indent=2), "2025_inventory_traceability_snapshot.json" if is_en else "114年_盤查追溯快照.json", "application/json")
    # Standalone export preserves values and metric IDs as attributes for audit use.
    report_lang = "en" if is_en else "zh-Hant"
    report_title = "2025 Demo GHG Inventory Report" if is_en else "114 年模擬盤查報告"
    report_html = f'<!doctype html><html lang="{report_lang}"><meta charset="utf-8"><title>{report_title}</title><style>body{{max-width:1000px;margin:40px auto;font-family:sans-serif;line-height:1.8}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ddd;padding:8px}}.report-number{{border:0;background:transparent;font:inherit;color:inherit}}.link-mark{{display:none}}.draft-note{{background:#fff4dc;padding:15px}}</style>' + payload["report"] + '</html>'
    downloads[2].download_button("↓ Download report HTML" if is_en else "↓ 下載報告 HTML", report_html, "2025_demo_ghg_inventory_report.html" if is_en else "114年_模擬溫室氣體盤查報告.html", "text/html")
    st.caption("The report HTML is a static snapshot. Click-through traceability is available in the Streamlit workspace." if is_en else "下載之報告 HTML 為數值快照；報告點選連動功能須在 Streamlit 工作台使用。")
    if st.session_state.audit_log:
        st.dataframe(st.session_state.audit_log, hide_index=True, width="stretch")
    else:
        st.caption("No edits yet. Double-click a workpaper value to add a revision entry." if is_en else "尚無修改。雙擊底稿數值可新增一筆修訂紀錄。")
    with st.popover("Reload initial demo data" if is_en else "重新載入初始模擬資料"):
        st.write("This clears edits and revision history for this session. Download any snapshots you need first." if is_en else "會清除本工作階段的修改與修訂紀錄，請先下載所需快照。")
        if st.button("Confirm reload" if is_en else "確認重新載入", type="primary"):
            st.session_state.inventory_rows = load_rows()
            st.session_state.original_rows = load_rows()
            st.session_state.revision = 0
            st.session_state.audit_log = []
            st.session_state.selected_metric = "total"
            st.session_state.workspace_epoch += 1
            st.session_state.source_info = {"filename": "內建模擬盤查底稿.csv", "version": "v1"}
            st.session_state.reviewed_report = None
            st.session_state.last_import = None
            st.rerun()

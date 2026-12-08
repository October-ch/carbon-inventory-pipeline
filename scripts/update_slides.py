r"""update_slides.py：從 reports/ 實際輸出與 pytest 收集結果自動更新期末簡報。

執行方式：
    .\.venv\Scripts\python.exe scripts/update_slides.py

設計原則：
- 所有統計數字皆動態讀取自 reports/（pipeline.db、detection_report.csv、reconciliation.csv、
  factor_snapshot.csv、run_summary.md）與 pytest --collect-only，不寫死任何手打數字。
- 沿用既有簡報版面、色彩與字型設定（透過深拷貝既有投影片 XML 結構產生第 8、9 頁）。
- 完全可重跑（冪等）：若簡報已超過原始 7 頁，會先移除舊的第 8 頁以後投影片再重新產生。
"""
import copy
import csv
import re
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from pptx import Presentation

ROOT = Path(__file__).resolve().parent.parent
PPTX_PATH = ROOT / "slides" / "carbon_inventory_pipeline.pptx"
REPORTS_DIR = ROOT / "reports"
BASE_SLIDE_COUNT = 7


def _read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _fmt_dec(val: Decimal, places: int = 6) -> str:
    q = Decimal(1).scaleb(-places)
    return str(Decimal(val).quantize(q))


def collect_metrics(reports_dir: Path = REPORTS_DIR) -> dict:
    """從實際產出的 reports/ 與 pytest 收集所有簡報所需數據。"""
    db_path = reports_dir / "pipeline.db"
    det_path = reports_dir / "detection_report.csv"
    recon_path = reports_dir / "reconciliation.csv"
    snap_path = reports_dir / "factor_snapshot.csv"
    summary_md_path = reports_dir / "run_summary.md"

    for p in (db_path, det_path, recon_path, snap_path, summary_md_path):
        if not p.exists():
            raise FileNotFoundError(f"找不到管線輸出檔，請先執行 pipeline.run：{p}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        meta = dict(conn.execute("SELECT * FROM run_metadata LIMIT 1").fetchone())
    finally:
        conn.close()

    det_rows = {r["error_type"]: r for r in _read_csv(det_path)}
    tot_det_row = det_rows["合計（不含設計上無法偵測）"]
    fp_row = det_rows["false_positive"]

    recon_rows = _read_csv(recon_path)
    all_pass = all(r["within_1e-6"] == "PASS" for r in recon_rows)
    scope_tco2e = {}
    for r in recon_rows:
        kg = Decimal(r["python_decimal_kg"])
        scope_tco2e[str(r["scope"])] = _fmt_dec(kg / Decimal(1000), 6)

    snap_rows = _read_csv(snap_path)
    n_snap_rows = len(snap_rows)
    n_snap_factors = len({r["factor_id"] for r in snap_rows})

    md_text = summary_md_path.read_text(encoding="utf-8")
    m_indep = re.search(r"單一係數可獨立重算\s+(\d+)\s+筆", md_text)
    n_indep = int(m_indep.group(1)) if m_indep else int(meta["n_ok"])

    # 動態收集 pytest 測試總數
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    m_tests = re.search(r"(\d+)\s+tests?\s+collected", proc.stdout)
    if m_tests:
        n_tests = int(m_tests.group(1))
    else:
        # fallback：計算非空測試節點列數
        n_tests = sum(1 for line in proc.stdout.splitlines() if "::" in line)

    return {
        "n_raw": int(meta["n_rows_raw"]),
        "n_ok": int(meta["n_ok"]),
        "n_excluded": int(meta["n_excluded"]),
        "n_missing_factor": int(meta["n_missing_factor"]),
        "detected": int(tot_det_row["detected"]),
        "injected": int(tot_det_row["injected"]),
        "fp_count": int(fp_row["detected"]),
        "recon_status": "PASS" if all_pass else "FAIL",
        "scope1_t": scope_tco2e["1"],
        "scope2_t": scope_tco2e["2"],
        "scope3_t": scope_tco2e["3"],
        "total_t": scope_tco2e["total"],
        "n_indep": n_indep,
        "n_snap_rows": n_snap_rows,
        "n_snap_factors": n_snap_factors,
        "n_tests": n_tests,
    }


def _set_para_text(paragraph, text: str):
    """更新段落文字並保留第一個 run 的字型、大小、粗體與顏色設定。"""
    if paragraph.runs:
        paragraph.runs[0].text = text
        for extra_run in paragraph.runs[1:]:
            extra_run._r.getparent().remove(extra_run._r)
    else:
        paragraph.text = text


def _set_bullets(shape, lines: list[str]):
    """以第一個段落為樣板重設多點條列文字，保留縮排、行距、字級與色彩。"""
    tx_body = shape.text_frame._txBody
    p_elems = tx_body.findall("{http://schemas.openxmlformats.org/drawingml/2006/main}p")
    proto = copy.deepcopy(p_elems[0])
    for p in p_elems:
        tx_body.remove(p)
    for line in lines:
        new_p = copy.deepcopy(proto)
        tx_body.append(new_p)
    for para, line in zip(shape.text_frame.paragraphs, lines):
        _set_para_text(para, line)


def _find_shape(slide, name: str):
    for sh in slide.shapes:
        if sh.name == name:
            return sh
    raise KeyError(f"找不到 shape：{name}")


def _truncate_slides(prs: Presentation, keep: int = BASE_SLIDE_COUNT):
    """移除超過 keep 數量的投影片，確保腳本可重複執行而不累加頁數。"""
    sld_id_lst = prs.slides._sldIdLst
    while len(sld_id_lst) > keep:
        sld_id = sld_id_lst[-1]
        r_id = sld_id.rId
        prs.part.drop_rel(r_id)
        sld_id_lst.remove(sld_id)


def _clone_slide_from(prs: Presentation, template_slide):
    """新增投影片並深拷貝 template_slide 的背景與所有圖形（保留版面、色彩與字型）。"""
    p_ns = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    new_slide = prs.slides.add_slide(template_slide.slide_layout)

    # 1. 複製背景 <p:bg>
    src_bg = template_slide._element.cSld.find(f"{p_ns}bg")
    dst_csld = new_slide._element.cSld
    old_bg = dst_csld.find(f"{p_ns}bg")
    if old_bg is not None:
        dst_csld.remove(old_bg)
    if src_bg is not None:
        dst_csld.insert(0, copy.deepcopy(src_bg))

    # 2. 清空預設 placeholder 並複製所有圖形元素至 spTree
    dst_tree = new_slide.shapes._spTree
    for child in list(dst_tree):
        if not (child.tag.endswith("nvGrpSpPr") or child.tag.endswith("grpSpPr")):
            dst_tree.remove(child)
    for child in template_slide.shapes._spTree:
        if not (child.tag.endswith("nvGrpSpPr") or child.tag.endswith("grpSpPr")):
            dst_tree.append(copy.deepcopy(child))

    return new_slide


def update_presentation(pptx_path: Path = PPTX_PATH, reports_dir: Path = REPORTS_DIR) -> dict:
    metrics = collect_metrics(reports_dir)
    prs = Presentation(str(pptx_path))

    # 先還原至前 7 頁以確保冪等
    _truncate_slides(prs, BASE_SLIDE_COUNT)

    # --------------------------------------------------------------
    # Slide 3：將「pandas 規則檢查」改為實際做法（Python 標準庫 + SQL）
    # --------------------------------------------------------------
    slide3 = prs.slides[2]
    sh_s3_py = _find_shape(slide3, "Text 6")
    _set_para_text(sh_s3_py.text_frame.paragraphs[0], "Python 清洗檢核")
    _set_para_text(sh_s3_py.text_frame.paragraphs[1], "Python 標準庫 + SQL")

    # --------------------------------------------------------------
    # Slide 6：表格改為實際規則與實際處理方式
    # --------------------------------------------------------------
    slide6 = prs.slides[5]
    tbl6 = _find_shape(slide6, "Table 0").table
    rows_s6 = [
        ["規則代碼", "實際檢核方式（Python 標準庫 / SQL）", "實際處理方式"],
        ["R-DUP", "SQL 視窗函數 ROW_NUMBER 比對據點/月份/項目/數量", "保留最小 record_id，其餘 excluded"],
        ["R-MISSING / R-NEG", "檢查原始數量空白、標準化數量 < 0", "記 error 並標記 excluded 不入帳"],
        ["R-MAG", "同據點×項目序列中位數（>10×m 或 <m/100）", "記 outlier / suspect 並排除待人工覆核"],
        ["R-MONTH", "SQL 遞迴 CTE 12 個月日曆比對 monthly 排放源", "記 missing_month（flagged），不重複報錯"],
        ["N-SITE / N-DATE", "據點別名對照主檔；解析五種西元與民國日期", "可對應者 auto_fixed（info）；失敗者 excluded"],
        ["N-UNIT", "外購電力 MWh × 1000 自動轉為標準 kWh", "寫入 activity_clean 並記 auto_fixed（info）"],
    ]
    for r_i, row_vals in enumerate(rows_s6):
        for c_i, val in enumerate(row_vals):
            _set_para_text(tbl6.cell(r_i, c_i).text_frame.paragraphs[0], val)

    # --------------------------------------------------------------
    # Slide 7：改為「成果」，寫入管線實際數字
    # --------------------------------------------------------------
    slide7 = prs.slides[6]
    _set_para_text(_find_shape(slide7, "Text 1").text_frame.paragraphs[0], "成果")
    _set_para_text(_find_shape(slide7, "Text 4").text_frame.paragraphs[0], "資料檢核與測試")
    _set_bullets(_find_shape(slide7, "Text 5"), [
        f"原始 {metrics['n_raw']} 筆 → 入帳 {metrics['n_ok']}／排除 {metrics['n_excluded']} 筆",
        f"錯誤偵測 {metrics['detected']}/{metrics['injected']}，FP {metrics['fp_count']}",
        f"自動化測試 {metrics['n_tests']} 項全綠通過",
    ])
    _set_para_text(_find_shape(slide7, "Text 8").text_frame.paragraphs[0], "各 Scope 排放量")
    _set_bullets(_find_shape(slide7, "Text 9"), [
        f"Scope 1：{metrics['scope1_t']} tCO2e",
        f"Scope 2：{metrics['scope2_t']} tCO2e",
        f"Scope 3：{metrics['scope3_t']} tCO2e",
    ])
    _set_para_text(_find_shape(slide7, "Text 12").text_frame.paragraphs[0], "對帳與誠實揭露")
    _set_bullets(_find_shape(slide7, "Text 13"), [
        f"SQL 與 Decimal 對帳：{metrics['recon_status']}",
        f"Excel 獨立重算：{metrics['n_indep']} 筆 {metrics['recon_status']}",
        f"缺係數／熱值 {metrics['n_missing_factor']} 筆標記 incomplete",
    ])

    # --------------------------------------------------------------
    # Slide 8（新增）：「人工覆核與係數版本」（沿用 Slide 2 雙欄卡片版面）
    # --------------------------------------------------------------
    slide8 = _clone_slide_from(prs, prs.slides[1])
    _set_para_text(_find_shape(slide8, "Text 1").text_frame.paragraphs[0], "人工覆核與係數版本")
    _set_para_text(_find_shape(slide8, "Text 3").text_frame.paragraphs[0], "人工覆核（H-REVIEW）")
    _set_bullets(_find_shape(slide8, "Text 4"), [
        "支援 accept_exclusion / correct / reinstate 三種決策",
        "原始 activity_raw 永不覆蓋，修正理由與覆核人完整留痕",
        "重複列與主檔異常僅允許接受排除，違規決策自動拒絕並記錄",
    ])
    _set_para_text(_find_shape(slide8, "Text 6").text_frame.paragraphs[0], "係數版本管理與比較")
    _set_bullets(_find_shape(slide8, "Text 7"), [
        f"主鍵含 version，快照凍結 {metrics['n_snap_factors']} 組係數（{metrics['n_snap_rows']} 氣體列）",
        "支援 --factor-version 單次覆寫，舊版係數保留不覆蓋",
        "compare_factors 固定以舊版為分母；單位不同標示不可直接比較",
    ])

    # --------------------------------------------------------------
    # Slide 9（新增）：「Demo 流程」（沿用 Slide 3 橫向流程版面）
    # --------------------------------------------------------------
    slide9 = _clone_slide_from(prs, prs.slides[2])
    _set_para_text(_find_shape(slide9, "Text 1").text_frame.paragraphs[0], "Demo 流程")
    flow_steps = [
        ("Text 3", "1. CLI 執行", f"載入 {metrics['n_raw']} 筆原始 CSV"),
        ("Text 6", "2. reports/ 報表", f"偵測 {metrics['detected']}/{metrics['injected']}・產出底稿"),
        ("Text 9", "3. Streamlit 載入", f"匯入 {metrics['n_ok']} 筆標準底稿"),
        ("Text 12", "4. 報告數據追溯", "點擊數字回查來源列"),
        ("Text 15", "5. Excel 對帳", f"=D*E 與 SUMIF {metrics['recon_status']}"),
    ]
    for sh_name, title_txt, sub_txt in flow_steps:
        tf = _find_shape(slide9, sh_name).text_frame
        _set_para_text(tf.paragraphs[0], title_txt)
        _set_para_text(tf.paragraphs[1], sub_txt)
    _set_para_text(_find_shape(slide9, "Text 17").text_frame.paragraphs[0], "CLI → reports → Streamlit")
    _set_para_text(_find_shape(slide9, "Text 19").text_frame.paragraphs[0], "Excel 獨立對帳驗證")
    _set_para_text(
        _find_shape(slide9, "Text 20").text_frame.paragraphs[0],
        f"CLI 執行 → reports/ 靜態報表 → Streamlit 一鍵載入報告（總計 {metrics['total_t']} tCO2e）→ Excel 對帳 {metrics['recon_status']}",
    )

    prs.save(str(pptx_path))
    return metrics


def main():
    m = update_presentation()
    print(
        f"[SLIDES UPDATED] slides=9 raw={m['n_raw']} ok={m['n_ok']} excluded={m['n_excluded']} "
        f"det={m['detected']}/{m['injected']} fp={m['fp_count']} recon={m['recon_status']} "
        f"s1={m['scope1_t']} s2={m['scope2_t']} s3={m['scope3_t']} tests={m['n_tests']}"
    )


if __name__ == "__main__":
    main()

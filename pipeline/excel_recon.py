"""excel_recon：輸出 Excel 獨立對帳活頁簿（reconciliation_workbook.xlsx）。

設計重點：
- 工作表「明細」對單一 CO2e 係數列以 Excel 公式 `=D{r}*E{r}`（活動量 × 係數）獨立重算，不引用管線排放量欄。
- 多氣體燃料列無法以單一乘式重算，標記 `可獨立重算="N"` 並填入管線值，筆數同步記錄於 run_summary.md。
- 工作表「對帳」以 SUMIF 公式指向「明細」彙總各 Scope 與總計，與 Python Decimal 合計比對（門檻 1e-6 kg）。
- 固定 workbook properties（created / modified = 2025-01-01T00:00:00），確保儲存格內容冪等（I4）。
"""
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.writer.excel import ExcelWriter

FIXED_TIMESTAMP = datetime(2025, 1, 1, 0, 0, 0)
_SCOPE_DIGITS = re.compile(r"(\d+)")


def _extract_scope_int(wrow) -> int:
    cat = str(wrow.get("category", "")).strip()
    if cat.isdigit():
        return int(cat)
    sc = wrow.get("scope")
    if isinstance(sc, int):
        return sc
    m = _SCOPE_DIGITS.search(str(sc or ""))
    if m:
        return int(m.group(1))
    raise ValueError(f"無法從底稿列解析 scope 整數：{wrow!r}")


def _is_multi_gas_row(wrow) -> bool:
    if "n_gas_rows" in wrow and wrow["n_gas_rows"] is not None:
        return int(wrow["n_gas_rows"]) > 1
    if "is_multi_gas" in wrow:
        return bool(wrow["is_multi_gas"])
    return wrow.get("sheet") == "燃料底稿"


def count_recalculable(worksheet_rows: list[dict]) -> tuple[int, int]:
    """回傳 (可獨立重算筆數, 多氣體無法單一乘式重算筆數)。"""
    n_non_indep = sum(1 for r in worksheet_rows if _is_multi_gas_row(r))
    return len(worksheet_rows) - n_non_indep, n_non_indep


def write_reconciliation_workbook(worksheet_rows: list[dict], py_totals: dict[int, Decimal], out_path) -> Path:
    """寫出 Excel 獨立對帳活頁簿，回傳輸出路徑 Path。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    wb.properties.created = FIXED_TIMESTAMP
    wb.properties.modified = FIXED_TIMESTAMP
    wb.properties.creator = "carbon-inventory-pipeline"
    wb.properties.lastModifiedBy = "carbon-inventory-pipeline"

    # 1. 工作表「明細」
    ws_detail = wb.active
    ws_detail.title = "明細"
    ws_detail.append([
        "row_id",
        "scope",
        "item",
        "activity",
        "factor",
        "unit",
        "factor_unit",
        "excel_co2e_kg",
        "pipeline_co2e_kg",
        "可獨立重算",
    ])

    for idx, wrow in enumerate(worksheet_rows, start=2):
        row_id = str(wrow.get("row_id") or wrow.get("record_id") or "")
        scope_int = _extract_scope_int(wrow)
        item = str(wrow.get("item", ""))
        act_dec = Decimal(str(wrow.get("activity") if wrow.get("activity") is not None else wrow.get("activity_qty", "0")))
        fac_dec = Decimal(str(wrow.get("factor", "0")))
        unit = str(wrow.get("unit") or wrow.get("activity_unit") or "")
        factor_unit = str(wrow.get("factor_unit", ""))
        multi_gas = _is_multi_gas_row(wrow)

        if "co2e_kg_raw" in wrow and wrow["co2e_kg_raw"] is not None:
            pipe_dec = Decimal(str(wrow["co2e_kg_raw"]))
        elif not multi_gas:
            pipe_dec = act_dec * fac_dec
        else:
            pipe_dec = Decimal(str(wrow.get("co2e_kg", "0")))

        if multi_gas:
            excel_co2e_cell = float(pipe_dec)
            indep_flag = "N"
        else:
            excel_co2e_cell = f"=D{idx}*E{idx}"
            indep_flag = "Y"

        ws_detail.append([
            row_id,
            scope_int,
            item,
            float(act_dec),
            float(fac_dec),
            unit,
            factor_unit,
            excel_co2e_cell,
            float(pipe_dec),
            indep_flag,
        ])

    # 2. 工作表「對帳」
    ws_recon = wb.create_sheet(title="對帳")
    ws_recon.append(["scope", "excel_sum_kg", "pipeline_kg", "diff_kg", "result"])

    end_r = max(len(worksheet_rows) + 1, 2)
    for sr, sc in enumerate((1, 2, 3), start=2):
        p_val = Decimal(py_totals.get(sc, Decimal(0)))
        ws_recon.append([
            sc,
            f"=SUMIF(明細!$B$2:$B${end_r},A{sr},明細!$H$2:$H${end_r})",
            float(p_val),
            f"=B{sr}-C{sr}",
            f'=IF(ABS(D{sr})<0.000001,"PASS","FAIL")',
        ])

    p_total = sum((Decimal(v) for v in py_totals.values()), Decimal(0))
    ws_recon.append([
        "total",
        f'=SUMIF(明細!$B$2:$B${end_r},">0",明細!$H$2:$H${end_r})',
        float(p_total),
        "=B5-C5",
        '=IF(ABS(D5)<0.000001,"PASS","FAIL")',
    ])

    # 3. 工作表「說明」
    ws_info = wb.create_sheet(title="說明")
    ws_info.append(["項目", "說明"])
    ws_info.append([
        "獨立重算原則",
        "本檔案獨立以「活動量 × 係數」Excel 公式（=D*E）重算單一係數項目之排放量，不引用管線計算結果欄（pipeline_co2e_kg）。",
    ])
    ws_info.append([
        "Scope 彙總與對帳",
        "「對帳」工作表透過 SUMIF 公式直接彙總「明細」之 excel_co2e_kg，與管線 Python Decimal 合計（pipeline_kg）比對，絕對差值 < 0.000001 kgCO2e 判定為 PASS。",
    ])
    ws_info.append([
        "多氣體燃料限制",
        "多氣體燃料（CO2 / CH4 / N2O）因涉及低位熱值（NCV）、熱量換算（4.1868e-9 TJ/kcal）與三氣體不同 GWP，無法以單一底稿乘式獨立重算，故標記「可獨立重算 = N」並填入管線值，筆數同步記錄於 run_summary.md。",
    ])

    # 直接透過 ExcelWriter 寫出，避免 openpyxl.save_workbook 覆寫 properties.modified
    with ZipFile(str(out_path), "w", ZIP_DEFLATED, allowZip64=True) as archive:
        ExcelWriter(wb, archive).save()
    return out_path

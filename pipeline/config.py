"""共用設定：路徑、常數與讀取設定檔（config/*.csv）的小工具。

這裡只放「不會隨資料變動」的東西。所有係數數值都在 config/*.csv，
程式碼裡不寫死任何排放係數、熱值或 GWP。
"""
import csv
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
SQL_DIR = ROOT / "sql"
QUERY_DIR = SQL_DIR / "queries"

# 盤查年度（R-MONTH 日曆與熱值年度使用）
INVENTORY_YEAR = 2025

# 單位換算常數：1 kcal = 4.1868 × 10^-9 TJ（任務規格 5.1）
KCAL_TO_TJ = Decimal("4.1868E-9")

# MWh → kWh
MWH_TO_KWH = Decimal(1000)

# R-MAG 參數
MAG_MIN_POINTS = 6           # 序列有效筆數至少 6 筆才檢查
MAG_OUTLIER_RATIO = Decimal(10)     # 數量 > 10 × 中位數 → outlier
MAG_SUSPECT_RATIO = Decimal(100)    # 數量 < 中位數 / 100 → unit_magnitude_suspect

# 燃料燃燒各氣體對應的 GWP 鍵（CH4 採石化甲烷 30，見 config/gwp.csv 與 DECISIONS.md）
FUEL_GAS_GWP_KEY = {"CO2": "CO2", "CH4": "CH4_fossil", "N2O": "N2O"}

# 各排放源類型預期的活動量單位（單位不符就不計算）
EXPECTED_UNIT = {
    "purchased_electricity": "kWh",
    "stationary": "L",
    "mobile": "L",
    "fugitive": "kg",
    "business_travel": "pkm",
}
FUEL_SOURCE_TYPES = {"stationary", "mobile"}

# 計算階段（非資料品質）的錯誤類型：不計入偵測率的 false positive
CALC_ERROR_TYPES = {"factor_missing", "source_unmapped", "unit_mismatch"}


def read_csv(path):
    """以 utf-8-sig 讀取 CSV（可處理 BOM），回傳 list[dict]，欄位值為原始字串。"""
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, fieldnames, rows):
    """以 utf-8-sig 寫出 CSV（Excel 開啟不亂碼），換行固定為 \\n 以確保跨平台 hash 一致。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def to_decimal(value):
    """把字串或 SQLite REAL 轉成 Decimal；空值回傳 None。

    REAL 先轉 str：Python 的 float repr 是最短可逆表示，
    因此 23450.9 會得到 Decimal('23450.9') 而不是二進位誤差值。
    """
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    return Decimal(text)


def fmt_dec(value, places=6):
    """固定小數位格式化 Decimal（報表輸出用，確保每次輸出字串相同）。"""
    if value is None:
        return ""
    q = Decimal(1).scaleb(-places)
    return str(Decimal(value).quantize(q))

"""產生模擬原始活動量 CSV（含刻意注入的錯誤）與答案對照表。
固定亂數種子，重跑結果一致。所有數值皆為模擬，不代表任何真實企業。

用法：
    python generate_raw_data.py                         # 預設：種子 2025，輸出到目前目錄（與原版完全相同）
    python generate_raw_data.py --seed 7 --outdir tmp/  # 換種子、指定輸出目錄（A9 換種子重測用）
"""
import argparse, csv, os, random

YEAR = 2025
SITES = {  # 標準名稱: (代碼, 名稱變體)
    "台北總部":   ("TPE", ["台北總公司", "Taipei HQ"]),
    "桃園廠":     ("TYN", ["桃園工廠", "Taoyuan Plant"]),
    "台中倉儲":   ("TXG", ["台中倉庫", "Taichung WH"]),
    "高雄辦公室": ("KHH", ["高雄辦事處", "Kaohsiung Office"]),
}
SUMMER = {6: 1.12, 7: 1.25, 8: 1.28, 9: 1.15}


def generate(seed=2025, outdir="."):
    """依種子產生 activity_raw.csv、injected_errors_key.csv、sites.csv、emission_factors_template.csv。
    亂數呼叫順序與原版完全一致，因此預設參數的輸出位元組與原版相同。"""
    rng = random.Random(seed)
    os.makedirs(outdir, exist_ok=True)

    def jitter(base, pct=0.08):
        return round(base * (1 + rng.uniform(-pct, pct)), 1)

    rows = []  # 每列: dict(site, month, category, item, qty, unit, code)
    def add(site, month, category, item, qty, unit, code):
        rows.append(dict(site=site, month=month, category=category, item=item,
                         qty=qty, unit=unit, code=code, tags=[]))

    # 用電 kWh
    elec_base = {"台北總部": 32000, "桃園廠": 108000, "台中倉儲": 22000, "高雄辦公室": 10000}
    for s, b in elec_base.items():
        for m in range(1, 13):
            add(s, m, "用電", "外購電力", jitter(b * SUMMER.get(m, 1.0)), "kWh", "ELE")
    # 燃料 L
    fuel = [("桃園廠", "柴油", 450), ("台中倉儲", "柴油", 220), ("台北總部", "汽油", 280), ("高雄辦公室", "汽油", 150)]
    for s, item, b in fuel:
        for m in range(1, 13):
            add(s, m, "燃料", item, jitter(b, 0.15), "L", "FUE")
    # 冷媒 kg（年度少數幾次補充）
    for s, m, kg in [("桃園廠", 3, 3.2), ("桃園廠", 8, 4.5), ("台北總部", 6, 1.8), ("台中倉儲", 9, 2.4), ("高雄辦公室", 7, 1.2)]:
        add(s, m, "冷媒", "R-410A", kg, "kg", "REF")
    # 差旅 pkm
    for m in range(1, 13):
        add("台北總部", m, "差旅", "高鐵", jitter(1100, 0.3), "pkm", "TRV")
    for m, km in [(3, 2400), (6, 4100), (9, 1900), (11, 3300)]:
        add("台北總部", m, "差旅", "飛機", float(km), "pkm", "TRV")

    def pick(pool, n):
        chosen = rng.sample(pool, n)
        for c in chosen:
            pool.remove(c)
        return chosen

    elec = [r for r in rows if r["category"] == "用電"]
    pool = list(rows)
    key = []  # (error_type, row_or_None, description)

    # 缺月：刪除 3 筆
    for r in pick(pool, 3):
        rows.remove(r)
        key.append(("missing_month", None, f"{r['site']} {YEAR}-{r['month']:02d} {r['category']}/{r['item']} 整筆缺漏"))
    pool = [r for r in pool if r in rows]
    elec_pool = [r for r in elec if r in pool]

    # 單位換成 MWh（數值同步換算，合法但需轉換）
    for r in pick(elec_pool, 3):
        r["qty"] = round(r["qty"] / 1000, 3); r["unit"] = "MWh"; r["tags"].append(("unit_mwh_convertible", "單位為 MWh，需換算為 kWh"))
        pool.remove(r)
    # 單位寫 kWh 但數值是 MWh 量級（可疑）
    for r in pick(elec_pool, 2):
        r["qty"] = round(r["qty"] / 1000, 3); r["tags"].append(("unit_magnitude_suspect", "單位寫 kWh 但數量級像 MWh"))
        pool.remove(r)
    # 負值
    for r in pick(elec_pool, 1):
        r["qty"] = -abs(r["qty"]); r["tags"].append(("negative_value", "數量為負值"))
        pool.remove(r)
    # 離群值（多打零）
    for r in pick([x for x in pool if x["category"] in ("用電", "燃料")], 2):
        r["qty"] = round(r["qty"] * 50, 1); r["tags"].append(("outlier", "數量約為正常值 50 倍"))
        pool.remove(r)
    # 缺值
    for r in pick([x for x in pool if x["category"] == "燃料"], 1):
        r["qty"] = None; r["tags"].append(("missing_value", "數量空白"))
        pool.remove(r)
    # 據點名稱變體 / 日期格式變體
    for r in pick(list(rows), 8):
        r["site_out"] = rng.choice(SITES[r["site"]][1]); r["tags"].append(("site_name_variant", f"據點寫成 {r['site_out']}"))
    fmt_choices = ["slash", "roc", "dot", "us"]
    for r in pick(list(rows), 8):
        r["fmt"] = rng.choice(fmt_choices); r["tags"].append(("date_format", f"日期格式 {r['fmt']}"))

    def fmt_date(r):
        m = r["month"]
        f = r.get("fmt")
        if f == "slash": return f"{YEAR}/{m}/1"
        if f == "roc":   return f"{YEAR-1911}/{m:02d}/01"
        if f == "dot":   return f"{YEAR}.{m:02d}"
        if f == "us":    return f"{m:02d}/{YEAR}"
        return f"{YEAR}-{m:02d}-01"

    order = {"用電": 0, "燃料": 1, "冷媒": 2, "差旅": 3}
    rows.sort(key=lambda r: (order[r["category"]], r["site"], r["month"]))

    # 重複列：3 筆（內容相同、另一個流水號）
    dups = []
    for r in rng.sample([x for x in rows if x["qty"] and x["qty"] > 0 and not x["tags"]], 3):
        d = dict(r); d["tags"] = [("duplicate", "與另一筆內容完全相同")]; d["dup_of"] = r
        dups.append(d)
    rows.extend(dups)

    with open(os.path.join(outdir, "activity_raw.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["record_id", "site_name", "period", "category", "item", "quantity", "unit", "voucher_no", "remark"])
        for i, r in enumerate(rows, 1):
            r["record_id"] = f"R{i:04d}"
            code = SITES[r["site"]][0]
            voucher = f"{r['code']}-{code}-{YEAR}{r['month']:02d}"
            w.writerow([r["record_id"], r.get("site_out", r["site"]), fmt_date(r), r["category"], r["item"],
                        "" if r["qty"] is None else r["qty"], r["unit"], voucher, ""])

    with open(os.path.join(outdir, "injected_errors_key.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["record_id", "error_type", "description"])
        for r in rows:
            for t, d in r["tags"]:
                w.writerow([r["record_id"], t, d + (f"（重複自 {r['dup_of']['record_id']}）" if t == "duplicate" else "")])
        for t, _, d in key:
            w.writerow(["", t, d])

    with open(os.path.join(outdir, "sites.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["site_code", "site_name", "alias_1", "alias_2"])
        for name, (code, al) in SITES.items():
            w.writerow([code, name, al[0], al[1]])

    with open(os.path.join(outdir, "emission_factors_template.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["factor_id", "category", "item", "activity_unit", "ef_value", "ef_unit", "source_org", "source_doc", "announce_year", "version", "status"])
        for fid, cat, item, unit, efu in [
            ("EF-ELE", "用電", "外購電力", "kWh", "kgCO2e/kWh"),
            ("EF-DSL", "燃料", "柴油", "L", "kgCO2e/L"),
            ("EF-GSL", "燃料", "汽油", "L", "kgCO2e/L"),
            ("EF-R410A", "冷媒", "R-410A", "kg", "GWP（kgCO2e/kg）"),
            ("EF-HSR", "差旅", "高鐵", "pkm", "kgCO2e/pkm"),
            ("EF-AIR", "差旅", "飛機", "pkm", "kgCO2e/pkm")]:
            w.writerow([fid, cat, item, unit, "", efu, "", "", "", "", "待填"])
    print(len(rows), "筆原始活動量")
    return len(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="產生模擬原始活動量 CSV 與答案對照表")
    ap.add_argument("--seed", type=int, default=2025, help="亂數種子（預設 2025）")
    ap.add_argument("--outdir", default=".", help="輸出目錄（預設為目前目錄）")
    a = ap.parse_args()
    generate(a.seed, a.outdir)

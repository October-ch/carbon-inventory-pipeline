-- =============================================================
-- 碳盤查資料管線 schema（SQLite）
-- 原則：
--   1. activity_raw 原樣保存（全部 TEXT），永不修改。
--   2. 所有修正與排除寫在 activity_clean 與 validation_log。
--   3. 係數數值以 TEXT 保存原始字串，計算時轉 Python Decimal，避免浮點誤差。
-- =============================================================
PRAGMA foreign_keys = ON;

-- 據點主檔與別名
CREATE TABLE IF NOT EXISTS sites (
    site_code TEXT PRIMARY KEY,
    site_name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS site_alias (
    alias     TEXT PRIMARY KEY,
    site_code TEXT NOT NULL REFERENCES sites(site_code)
);

-- 原始活動量：原樣，全 TEXT
CREATE TABLE IF NOT EXISTS activity_raw (
    record_id   TEXT PRIMARY KEY,
    site_name   TEXT,
    period      TEXT,
    category    TEXT,
    item        TEXT,
    quantity    TEXT,
    unit        TEXT,
    voucher_no  TEXT,
    remark      TEXT,
    source_file TEXT,
    loaded_at   TEXT
);

-- 清洗後活動量：一筆原始資料對應一筆，status 決定是否入帳
CREATE TABLE IF NOT EXISTS activity_clean (
    record_id      TEXT PRIMARY KEY REFERENCES activity_raw(record_id),
    site_code      TEXT REFERENCES sites(site_code),
    period_month   TEXT,
    category       TEXT,
    item           TEXT,
    quantity_std   REAL,
    unit_std       TEXT,
    status         TEXT NOT NULL CHECK (status IN ('ok', 'excluded')),
    exclude_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_clean_key ON activity_clean(site_code, category, item, period_month);
CREATE INDEX IF NOT EXISTS idx_clean_status ON activity_clean(status);

-- 檢核紀錄：record_id 可為 NULL（例如缺月）
CREATE TABLE IF NOT EXISTS validation_log (
    log_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id     TEXT REFERENCES activity_raw(record_id),
    rule_id       TEXT NOT NULL,
    error_type    TEXT NOT NULL,
    severity      TEXT NOT NULL CHECK (severity IN ('error', 'warn', 'info')),
    action        TEXT NOT NULL CHECK (action IN ('excluded', 'auto_fixed', 'flagged', 'manual_fixed')),
    detail        TEXT,
    review_status TEXT NOT NULL DEFAULT 'open' CHECK (review_status IN ('open', 'accepted', 'corrected', 'reinstated')),
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_log_record ON validation_log(record_id);
CREATE INDEX IF NOT EXISTS idx_log_type ON validation_log(error_type);

-- 排放源設定（據點 × 項目 → scope、類型、係數）
CREATE TABLE IF NOT EXISTS emission_sources (
    source_id          TEXT PRIMARY KEY,
    site_code          TEXT NOT NULL REFERENCES sites(site_code),
    category           TEXT NOT NULL,
    item               TEXT NOT NULL,
    scope              INTEGER NOT NULL CHECK (scope IN (1, 2, 3)),
    source_type        TEXT NOT NULL,
    factor_id          TEXT NOT NULL,
    expected_frequency TEXT NOT NULL CHECK (expected_frequency IN ('monthly', 'event')),
    UNIQUE (site_code, category, item)
);

-- 排放係數（每個氣體 × 版本一列；保留歷史版本不覆蓋）
CREATE TABLE IF NOT EXISTS emission_factors (
    factor_id     TEXT NOT NULL,
    gas           TEXT NOT NULL,
    ef_value      TEXT,            -- 空值代表缺係數（pending）
    ef_unit       TEXT,
    activity_unit TEXT,
    source_org    TEXT,
    source_doc    TEXT,
    data_year     TEXT,
    announce_year TEXT,
    version       TEXT NOT NULL DEFAULT '',
    factor_basis  TEXT,
    status        TEXT NOT NULL CHECK (status IN ('verified', 'assumption', 'pending', 'TEST_ONLY')),
    note          TEXT,
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    PRIMARY KEY (factor_id, gas, version)
);

-- 本次執行選用的係數版本（每個 factor_id × gas 唯一一版）
CREATE TABLE IF NOT EXISTS factor_selection (
    factor_id TEXT NOT NULL,
    gas       TEXT NOT NULL,
    version   TEXT NOT NULL,
    PRIMARY KEY (factor_id, gas),
    FOREIGN KEY (factor_id, gas, version) REFERENCES emission_factors(factor_id, gas, version)
);

-- 低位熱值（kcal/L）
CREATE TABLE IF NOT EXISTS heating_values (
    fuel           TEXT NOT NULL,
    year           INTEGER NOT NULL,
    ncv_kcal_per_l TEXT,           -- 空值代表待填
    source         TEXT,
    status         TEXT NOT NULL CHECK (status IN ('verified', 'assumption', 'pending', 'TEST_ONLY')),
    PRIMARY KEY (fuel, year)
);

-- 全球暖化潛勢（status 為本專案額外欄位，方便列出假設）
CREATE TABLE IF NOT EXISTS gwp (
    gas    TEXT PRIMARY KEY,
    gwp    TEXT NOT NULL,
    source TEXT,
    note   TEXT,
    status TEXT NOT NULL DEFAULT 'verified' CHECK (status IN ('verified', 'assumption', 'pending'))
);

-- 計算結果：逐筆、逐氣體
CREATE TABLE IF NOT EXISTS inventory_result (
    result_id        TEXT PRIMARY KEY,
    record_id        TEXT NOT NULL REFERENCES activity_clean(record_id),
    site_code        TEXT NOT NULL REFERENCES sites(site_code),
    period_month     TEXT NOT NULL,
    scope            INTEGER NOT NULL CHECK (scope IN (1, 2, 3)),
    category         TEXT NOT NULL,
    item             TEXT NOT NULL,
    gas              TEXT NOT NULL,
    activity_qty_std REAL NOT NULL,
    factor_id        TEXT NOT NULL,
    factor_version   TEXT,
    co2e_kg          REAL NOT NULL,
    calc_note        TEXT
);
CREATE INDEX IF NOT EXISTS idx_result_record ON inventory_result(record_id);
CREATE INDEX IF NOT EXISTS idx_result_scope ON inventory_result(scope, site_code, period_month);

-- 執行紀錄
CREATE TABLE IF NOT EXISTS run_metadata (
    run_id           TEXT PRIMARY KEY,
    started_at       TEXT,
    git_commit       TEXT,
    input_sha256     TEXT,
    status           TEXT NOT NULL CHECK (status IN ('complete', 'incomplete')),
    n_rows_raw       INTEGER,
    n_ok             INTEGER,
    n_excluded       INTEGER,
    n_missing_factor INTEGER
);

-- 人工覆核決策紀錄（含套用與被拒絕之決策，原始 activity_raw 永不修改）
CREATE TABLE IF NOT EXISTS review_decision (
    decision_id        TEXT PRIMARY KEY,
    record_id          TEXT,
    error_type         TEXT,
    decision           TEXT NOT NULL CHECK (decision IN ('accept_exclusion', 'correct', 'reinstate')),
    original_quantity  TEXT,
    corrected_quantity TEXT,
    corrected_unit     TEXT,
    reason             TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    reviewer           TEXT NOT NULL CHECK (length(trim(reviewer)) > 0),
    decided_at         TEXT NOT NULL CHECK (length(trim(decided_at)) > 0),
    applied            INTEGER NOT NULL CHECK (applied IN (0, 1)),
    reject_reason      TEXT
);

-- 本次執行係數快照（記錄該 run 實際選用之係數版本與數值）
CREATE TABLE IF NOT EXISTS run_factor_snapshot (
    run_id        TEXT NOT NULL REFERENCES run_metadata(run_id),
    factor_id     TEXT NOT NULL,
    gas           TEXT NOT NULL,
    version       TEXT NOT NULL,
    ef_value      TEXT,
    ef_unit       TEXT,
    activity_unit TEXT,
    status        TEXT NOT NULL,
    source_doc    TEXT,
    PRIMARY KEY (run_id, factor_id, gas)
);

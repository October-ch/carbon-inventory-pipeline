"""碳盤查資料管線（SQL × Python 資料驗證）。

資料流：原始 CSV → ingest → normalize → validate → calculate → export / evaluate。
入口：python -m pipeline.run --raw data/sim_raw/activity_raw.csv --db reports/pipeline.db --out reports/
"""

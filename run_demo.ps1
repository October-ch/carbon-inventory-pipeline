param(
    [ValidateSet("all", "pipeline", "app", "test", "slides")]
    [string]$Mode = "app"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$Python = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }

switch ($Mode) {
    "pipeline" {
        & $Python -m pipeline.run --raw data/sim_raw/activity_raw.csv --db reports/pipeline.db --out reports/
    }
    "test" {
        & $Python -m pytest -q
    }
    "slides" {
        & $Python -m pipeline.run --raw data/sim_raw/activity_raw.csv --db reports/pipeline.db --out reports/
        & $Python scripts/update_slides.py
    }
    "app" {
        & $Python -m streamlit run app/streamlit_app.py --server.address 127.0.0.1 --server.port 8501
    }
    "all" {
        & $Python -m pipeline.run --raw data/sim_raw/activity_raw.csv --db reports/pipeline.db --out reports/
        & $Python -m pytest -q
        & $Python -m streamlit run app/streamlit_app.py --server.address 127.0.0.1 --server.port 8501
    }
}

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (!(Test-Path ".venv")) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.12 is required." }
}
& ".venv\Scripts\python.exe" -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
& ".venv\Scripts\python.exe" scripts/download_dataset.py
if ($LASTEXITCODE -ne 0) { throw "Dataset download failed." }
& ".venv\Scripts\python.exe" scripts/audit_dataset.py
if ($LASTEXITCODE -ne 0) { throw "Dataset audit failed." }
if (!(Test-Path ".env")) { Copy-Item ".env.example" ".env" }
Write-Host "Setup complete. Run: .venv\Scripts\python.exe -m unittest discover -s tests -v"

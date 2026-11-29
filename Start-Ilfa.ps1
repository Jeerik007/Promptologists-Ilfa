param(
    [string]$Workbook,
    [int]$Port = 8501
)
$ErrorActionPreference = 'Stop'
# Keep script text ASCII-compatible with Windows PowerShell 5.1.
Set-Location -LiteralPath $PSScriptRoot
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
}
& $taskPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependencies were not installed. Check your network and pip settings.' }
if ($Workbook) {
    & $taskPython -m ilfa.importer --xlsx $Workbook
    if ($LASTEXITCODE -ne 0) { throw 'Workbook import failed. Application startup stopped.' }
}
& $taskPython -m streamlit run app.py --server.address 127.0.0.1 --server.port $Port

param([string]$EdlPath = "")
Set-Location $PSScriptRoot

# Ensure required packages are installed in the active Python environment
python -c "import duckdb, PIL" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing missing dependencies from requirements.txt..." -ForegroundColor Yellow
    python -m pip install -r .\requirements.txt
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if ($EdlPath) {
    python .\osv_agent_edit.py $EdlPath
} else {
    python .\osv_agent_edit.py
}

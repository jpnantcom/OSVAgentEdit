param([string]$EdlPath = "")
Set-Location $PSScriptRoot
if ($EdlPath) {
    python .\osv_agent_edit.py $EdlPath
} else {
    python .\osv_agent_edit.py
}

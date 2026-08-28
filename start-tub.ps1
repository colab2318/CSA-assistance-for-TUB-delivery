# Start (or restart) the TUB Assistant web UI on http://127.0.0.1:8765
# Usage: right-click -> "Run with PowerShell"  OR  .\start-tub.ps1

$ErrorActionPreference = 'Stop'
$port = 8765
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

# 1) Free the port if something is already listening on it.
$procs = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
         Select-Object -ExpandProperty OwningProcess -Unique
foreach ($p in $procs) {
    if ($p -and $p -ne 0) {
        Write-Host "Stopping existing process on port $port (PID $p)..."
        Stop-Process -Id $p -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Seconds 1

# 2) Move into the project and launch the server in the foreground.
Set-Location $root
$exe = Join-Path $root '.venv\Scripts\tub-assistant.exe'
if (-not (Test-Path $exe)) {
    Write-Error "tub-assistant.exe not found at $exe. Did you create the .venv?"
    exit 1
}

Write-Host ""
Write-Host "Starting TUB Assistant -> http://127.0.0.1:$port" -ForegroundColor Cyan
Write-Host "Press Ctrl+C in this window to stop the server." -ForegroundColor DarkGray
Write-Host ""

& $exe serve

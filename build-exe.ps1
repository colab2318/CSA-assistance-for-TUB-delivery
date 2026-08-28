#requires -Version 5.1
<#
    Build CSA TUB Assistant as a Windows .exe (PyInstaller onedir bundle).

    Output:  dist\TUBAssistant\TUBAssistant.exe
    The whole "dist\TUBAssistant" folder is what you ship/install.

    Usage:
        .\build-exe.ps1                  # full build
        .\build-exe.ps1 -SkipFrontend    # skip 'npm run build'
        .\build-exe.ps1 -Installer       # also build an Inno Setup installer
#>
param(
    [switch]$SkipFrontend,
    [switch]$Installer
)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $env:Path = "C:\Program Files\nodejs;" + $env:Path
}

# 1. Build the React frontend (Vite writes to ../webapp/static)
if (-not $SkipFrontend) {
    Write-Host "==> Building frontend (Vite)" -ForegroundColor Cyan
    Push-Location "$root\web"
    if (-not (Test-Path node_modules)) { npm install }
    npm run build
    Pop-Location
}
if (-not (Test-Path "$root\webapp\static\index.html")) {
    throw "webapp\static\index.html not found. Run 'npm run build' in web\ first."
}

# 2. Ensure backend venv has PyInstaller
$py = "$root\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    throw "Venv missing at $py. Create it and install requirements first."
}

Write-Host "==> Ensuring PyInstaller is installed" -ForegroundColor Cyan
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet pyinstaller

# 3. Run PyInstaller
Write-Host "==> Running PyInstaller" -ForegroundColor Cyan
Remove-Item -Recurse -Force "$root\build", "$root\dist" -ErrorAction SilentlyContinue
& $py -m PyInstaller "TUBAssistant.spec" --noconfirm --clean

$exe = "$root\dist\TUBAssistant\TUBAssistant.exe"
if (-not (Test-Path $exe)) { throw "Build failed: $exe not produced." }

# 4. Drop a sample .env next to the exe so users can configure the app
$envSample = @"
# CSA TUB Assistant - configuration
# Sign in with 'az login' before running the app (interactive WAM broker is used).

AZURE_OPENAI_ENDPOINT=https://<your-aoai>.openai.azure.com/
AZURE_OPENAI_DEPLOYMENT=gpt-4.1
AZURE_OPENAI_API_VERSION=2024-10-21

SHAREPOINT_SITE_ID=microsoft.sharepoint.com:/teams/<your-site>:
SHAREPOINT_LIBRARY=
SHAREPOINT_FOLDER_PATH=

AUTH_MODE=interactive
LOG_LEVEL=INFO
LOG_FORMAT=human
"@
Set-Content -Path "$root\dist\TUBAssistant\.env.sample" -Value $envSample -Encoding UTF8
if (Test-Path "$root\.env") {
    Copy-Item "$root\.env" "$root\dist\TUBAssistant\.env" -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "==> Build complete" -ForegroundColor Green
Write-Host "    Folder : $root\dist\TUBAssistant" -ForegroundColor Green
Write-Host "    Run    : $exe" -ForegroundColor Green

# 5. Optional: build a single-file installer with Inno Setup
if ($Installer) {
    $iss = "$root\installer.iss"
    if (-not (Test-Path $iss)) { throw "installer.iss not found." }
    $iscc = (Get-Command ISCC.exe -ErrorAction SilentlyContinue)
    if (-not $iscc) { throw "ISCC.exe (Inno Setup) not found in PATH. Install from https://jrsoftware.org/isinfo.php" }
    Write-Host "==> Building Inno Setup installer" -ForegroundColor Cyan
    & $iscc.Source $iss
    Write-Host "    Installer: $root\dist\TUBAssistant-Setup.exe" -ForegroundColor Green
}

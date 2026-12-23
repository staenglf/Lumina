<#
.SYNOPSIS
  Builds dist\Lumina\Lumina.exe (standalone, no Python installation required).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File build.ps1
  powershell -ExecutionPolicy Bypass -File build.ps1 -SkipTests
#>
param(
    [switch]$SkipTests,
    [switch]$Zip
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Creating virtual environment (.venv, Python 3.12)..." -ForegroundColor Cyan
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv venv .venv --python 3.12
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        py -3.12 -m venv .venv
    } else {
        python -m venv .venv
    }
}

Write-Host "Installing dependencies..." -ForegroundColor Cyan
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --python $py -r requirements-dev.txt
} else {
    & $py -m pip install --upgrade pip
    & $py -m pip install -r requirements-dev.txt
}
if ($LASTEXITCODE -ne 0) { throw "dependency installation failed" }

if (-not $SkipTests) {
    Write-Host "Running tests..." -ForegroundColor Cyan
    & $py -m pytest tests -q
    if ($LASTEXITCODE -ne 0) { throw "tests failed - fix them or use -SkipTests" }
}

Write-Host "Rendering icon..." -ForegroundColor Cyan
& $py tools\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "icon generation failed" }

# PyInstaller deletes dist\Lumina completely: never lose user files stored next to the EXE.
if (Get-Process -Name Lumina -ErrorAction SilentlyContinue) {
    throw "Lumina.exe is running - close it before building (the dist folder is replaced)"
}
if (Test-Path dist\Lumina) {
    $userFiles = Get-ChildItem dist\Lumina -Recurse -File -Include *.lumina, *.lmfx, *.cube, *.mp4, *.mov |
        Where-Object { $_.FullName -notlike "*\_internal\*" }
    if ($userFiles) {
        $list = ($userFiles | ForEach-Object { "  " + $_.FullName }) -join "`n"
        throw "dist\Lumina contains user files that the build would delete:`n$list`nMove them elsewhere first."
    }
}

Write-Host "Running PyInstaller..." -ForegroundColor Cyan
& $py -m PyInstaller lumina.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$exe = "dist\Lumina\Lumina.exe"
if (-not (Test-Path $exe)) { throw "build finished but $exe is missing" }
$size = (Get-ChildItem dist\Lumina -Recurse | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("Built {0} ({1:N0} MB folder)" -f $exe, $size) -ForegroundColor Green

if ($Zip) {
    $zipPath = "dist\Lumina-win64.zip"
    if (Test-Path $zipPath) { Remove-Item $zipPath }
    Compress-Archive -Path dist\Lumina -DestinationPath $zipPath
    Write-Host "Packed $zipPath" -ForegroundColor Green
}

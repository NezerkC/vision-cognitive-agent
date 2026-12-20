<#
.SYNOPSIS
    Freeze the Vision OS backend into dist/vision-backend/ (PyInstaller one-folder build).

.DESCRIPTION
    Uses the project virtualenv (.venv) with the "build" dependency group installed:
        uv pip install --python .venv/Scripts/python.exe pyinstaller pyinstaller-hooks-contrib
    Then runs PyInstaller with packaging/vision_backend.spec and smoke-tests the binary with --version.

.EXAMPLE
    pwsh -File packaging/build_backend.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not $Python) {
    $Python = Join-Path $root ".venv/Scripts/python.exe"
}
if (-not (Test-Path $Python)) {
    throw "Python interpreter not found: $Python"
}

Push-Location $root
try {
    & $Python -m PyInstaller --version | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller is not installed in $Python. Install the 'build' dependency group first."
    }

    $started = Get-Date
    & $Python -m PyInstaller `
        --noconfirm `
        --clean `
        --distpath (Join-Path $root "dist") `
        --workpath (Join-Path $root "build") `
        (Join-Path $root "packaging/vision_backend.spec")
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }
    $elapsed = (Get-Date) - $started

    $exe = Join-Path $root "dist/vision-backend/vision-backend.exe"
    $version = & $exe --version
    if ($LASTEXITCODE -ne 0) {
        throw "Smoke test failed: '$exe --version' exited with $LASTEXITCODE"
    }

    $sizeMb = (Get-ChildItem (Join-Path $root "dist/vision-backend") -Recurse -File |
        Measure-Object -Property Length -Sum).Sum / 1MB
    Write-Host ("Built {0} in {1:N0}s, {2:N0} MB -> {3}" -f $version, $elapsed.TotalSeconds, $sizeMb, $exe)
}
finally {
    Pop-Location
}

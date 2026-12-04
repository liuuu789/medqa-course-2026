$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    if (Test-Path .venv/Scripts/python.exe) {
        & ./.venv/Scripts/python.exe verify.py
    } else {
        & python verify.py
    }
    exit $LASTEXITCODE
} finally {
    Pop-Location
}

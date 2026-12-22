<#
.SYNOPSIS
  Builds dist\ReadAloud.exe (single file, no console) in a clean virtual environment.
#>
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

if (-not (Test-Path .venv)) { python -m venv .venv }
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller pillow
& $py make_icon.py
& $py -m PyInstaller --noconfirm --clean --onefile --windowed --name ReadAloud `
    --icon assets\readaloud.ico --add-data "assets\readaloud.ico;assets" `
    --add-data "assets\readaloud-36.png;assets" `
    --exclude-module PIL app.py
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }

$exe = Get-Item dist\ReadAloud.exe
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash
"$hash  ReadAloud.exe" | Set-Content -Encoding ascii dist\ReadAloud.exe.sha256
Write-Host ("Built {0} ({1:N1} MB)  SHA256 {2}" -f $exe.FullName, ($exe.Length / 1MB), $hash) -ForegroundColor Green

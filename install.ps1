<#
.SYNOPSIS
  Installs ReadAloud for the current user: Python packages and Start Menu shortcuts.
.PARAMETER StartAtLogin
  Also start ReadAloud automatically when you sign in to Windows.
.PARAMETER NoStart
  Don't start ReadAloud after installing.
#>
param([switch]$StartAtLogin, [switch]$NoStart)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# Find a real Python 3.10+ (skip the Microsoft Store placeholder).
$python = $null
foreach ($cand in @('python', 'py')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    try {
        $ver = & $cmd.Source -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    } catch { continue }
    if ($ver -and [version]$ver -ge [version]'3.10') { $python = $cmd.Source; break }
}
if (-not $python) {
    Write-Host 'Python 3.10 or newer was not found.' -ForegroundColor Red
    Write-Host 'Install it from https://www.python.org/downloads/windows/ (tick "Add python.exe to PATH"), then run this again.'
    exit 1
}
$pythonw = & $python -c "import os, sys; print(os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'))"
Write-Host "Using Python: $python"

Write-Host 'Installing packages...'
& $python -m pip install --disable-pip-version-check -q -r (Join-Path $here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Write-Host 'Package install failed.' -ForegroundColor Red; exit 1 }

function New-Shortcut($path, $script, $description) {
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $s.TargetPath = $pythonw
    $s.Arguments = '"' + (Join-Path $here $script) + '"'
    $s.WorkingDirectory = $here
    $s.Description = $description
    $s.IconLocation = (Join-Path $here 'assets\readaloud.ico') + ',0'
    $s.Save()
    Write-Host "Created $path"
}

$programs = [Environment]::GetFolderPath('Programs')
New-Shortcut (Join-Path $programs 'ReadAloud.lnk') 'readaloud.py' 'Start ReadAloud (hotkey text-to-speech)'
New-Shortcut (Join-Path $programs 'ReadAloud Settings.lnk') 'readaloud_gui.py' 'ReadAloud settings'
if ($StartAtLogin) {
    New-Shortcut (Join-Path ([Environment]::GetFolderPath('Startup')) 'ReadAloud.lnk') 'readaloud.py' 'Start ReadAloud at sign-in'
}

if (-not $NoStart) {
    Start-Process -FilePath $pythonw -ArgumentList ('"' + (Join-Path $here 'readaloud.py') + '"') -WorkingDirectory $here
    Write-Host 'ReadAloud is running. Select text anywhere and press Ctrl+Alt+R.' -ForegroundColor Green
}
Write-Host 'Open "ReadAloud Settings" from the Start Menu (or press Ctrl+Alt+O) to change voices and hotkeys.'

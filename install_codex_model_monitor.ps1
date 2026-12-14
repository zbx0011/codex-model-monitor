param(
    [switch]$StartNow,
    [string]$PythonwPath
)

$ErrorActionPreference = 'Stop'
$appPath = Join-Path $PSScriptRoot 'codex_model_monitor.py'
$watchdogPath = Join-Path $PSScriptRoot 'codex_model_monitor_watchdog.py'
if (-not (Test-Path -LiteralPath $appPath)) {
    throw "Monitor script not found: $appPath"
}
if (-not (Test-Path -LiteralPath $watchdogPath)) {
    throw "Watchdog script not found: $watchdogPath"
}

$pythonw = $PythonwPath
if ($pythonw -and -not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    throw "Python executable not found: $pythonw"
}
$pythonwCommand = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if (-not $pythonw -and $pythonwCommand) {
    $pythonw = $pythonwCommand.Source
}
if (-not $pythonw) {
    $pyCommand = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyCommand) {
        $pythonExe = (& $pyCommand.Source -3 -c 'import sys; print(sys.executable)').Trim()
        if ($pythonExe) {
            $candidate = Join-Path (Split-Path -Parent $pythonExe) 'pythonw.exe'
            if (Test-Path -LiteralPath $candidate) { $pythonw = $candidate }
        }
    }
}
if (-not $pythonw) {
    throw 'pythonw.exe was not found. Install Python 3.10+ and add it to PATH.'
}

$startup = [Environment]::GetFolderPath('Startup')
$shortcutPath = Join-Path $startup 'Codex Model Monitor.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '"' + $watchdogPath + '"'
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.WindowStyle = 7
$shortcut.Description = 'Codex AA model monitor supervisor (follows Codex lifecycle)'
$shortcut.Save()

$showPath = Join-Path $PSScriptRoot 'show_monitor.py'
if (Test-Path -LiteralPath $showPath -PathType Leaf) {
    $showShortcutPath = Join-Path ([Environment]::GetFolderPath('Programs')) 'Show Codex Model Monitor.lnk'
    $showShortcut = $shell.CreateShortcut($showShortcutPath)
    $showShortcut.TargetPath = $pythonw
    $showShortcut.Arguments = '"' + $showPath + '"'
    $showShortcut.WorkingDirectory = $PSScriptRoot
    $showShortcut.Save()
}

Write-Host "Added startup shortcut: $shortcutPath"
Write-Host 'The supervisor restarts the monitor after an unexpected exit; the overlay hides when Codex is minimized, closed, or behind another app.'
Write-Host 'Toggle hotkey: Ctrl+Alt+M'

if ($StartNow) {
    Start-Process -FilePath $pythonw -ArgumentList ('"' + $watchdogPath + '"') -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
    Write-Host 'Monitor supervisor started.'
}

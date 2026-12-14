param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'CodexModelMonitorApp'),
    [switch]$ValidateOnly,
    [string]$SourceDirectory
)
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# Use an existing Python with Tkinter. Never modify the global Python packages.
$python = Get-Command python.exe -ErrorAction SilentlyContinue
if ($python) { $python = $python.Source }
else {
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) { $python = (& $launcher.Source -3 -c 'import sys; print(sys.executable)').Trim() }
}
if (-not $python) { throw 'Install Python 3.10+ with Tcl/Tk and PATH enabled, then run this command again.' }
& $python -c 'import sys, tkinter; assert sys.version_info >= (3, 10), "Python 3.10+ required"'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.10+ with Tkinter is required.' }

$version = 'install-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$destination = Join-Path ([IO.Path]::GetFullPath($InstallRoot)) $version
New-Item -ItemType Directory -Path $destination -Force | Out-Null
if ($SourceDirectory) {
    # Offline acceptance uses the same deployment steps without touching startup.
    $source = [IO.Path]::GetFullPath($SourceDirectory)
} else {
    $zip = Join-Path $destination 'source.zip'
    Invoke-WebRequest -Uri 'https://github.com/zbx0011/codex-model-monitor/archive/refs/heads/main.zip' -OutFile $zip -UseBasicParsing
    Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $destination 'source')
    $source = Join-Path $destination 'source/codex-model-monitor-main'
}
foreach ($name in @('codex_model_monitor.py','codex_model_monitor_watchdog.py','show_monitor.py','requirements.txt','install_codex_model_monitor.ps1','uninstall_codex_model_monitor.ps1')) {
    Copy-Item -LiteralPath (Join-Path $source $name) -Destination (Join-Path $destination $name)
}
$venv = Join-Path $destination '.venv'
& $python -m venv $venv
if ($LASTEXITCODE -ne 0) { throw 'Creating the isolated Python environment failed.' }
$venvPython = Join-Path $venv 'Scripts/python.exe'
& $venvPython -m pip install -r (Join-Path $destination 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Installing dependencies failed; startup was not changed.' }
& $venvPython -m py_compile (Join-Path $destination 'codex_model_monitor.py') (Join-Path $destination 'codex_model_monitor_watchdog.py') (Join-Path $destination 'show_monitor.py')
if ($LASTEXITCODE -ne 0) { throw 'Source validation failed; startup was not changed.' }
& $venvPython -c 'import tkinter, comtypes'
if ($LASTEXITCODE -ne 0) { throw 'Dependency validation failed; startup was not changed.' }
if (-not $ValidateOnly) {
    & (Join-Path $destination 'install_codex_model_monitor.ps1') -PythonwPath (Join-Path $venv 'Scripts/pythonw.exe') -StartNow
}
Write-Host "Deployment validated: $destination"
if ($ValidateOnly) { Write-Host 'Validation only: startup and running processes were not changed.' }

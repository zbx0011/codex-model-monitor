$ErrorActionPreference = 'Stop'
$startup = [Environment]::GetFolderPath('Startup')
$shortcutPath = Join-Path $startup 'Codex Model Monitor.lnk'
if (Test-Path -LiteralPath $shortcutPath) {
    Remove-Item -LiteralPath $shortcutPath -Force
    Write-Host "Removed startup shortcut: $shortcutPath"
} else {
    Write-Host 'Startup shortcut not found.'
}

$showShortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'Show Codex Model Monitor.lnk'
if (Test-Path -LiteralPath $showShortcut -PathType Leaf) {
    Remove-Item -LiteralPath $showShortcut -Force
}

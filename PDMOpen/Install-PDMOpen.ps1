# Registers the pdmopen: protocol for the current user (HKCU, no admin needed).
# Install:    powershell -ExecutionPolicy Bypass -File Install-PDMOpen.ps1
# Uninstall:  powershell -ExecutionPolicy Bypass -File Install-PDMOpen.ps1 -Uninstall
param([switch]$Uninstall)

$key = 'HKCU:\Software\Classes\pdmopen'
if ($Uninstall) { Remove-Item $key -Recurse -Force -ErrorAction SilentlyContinue; 'Removed pdmopen: handler.'; return }

$handler = Join-Path $PSScriptRoot 'PDMOpen.ps1'
New-Item "$key\shell\open\command" -Force | Out-Null
Set-ItemProperty $key -Name '(default)' -Value 'URL:PDM Open'
New-ItemProperty $key -Name 'URL Protocol' -Value '' -Force | Out-Null
Set-ItemProperty "$key\shell\open\command" -Name '(default)' -Value "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$handler`" `"%1`""
"Installed. pdmopen: links now run $handler"

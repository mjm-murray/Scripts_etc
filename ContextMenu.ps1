<#
Context menu manager (per-user, no admin needed). Run:  pwsh C:\Users\mmurray\Tools\ContextMenu.ps1
Everything is written under HKCU, so changes only affect this user and are reversible.
#>

$ErrorActionPreference = 'Stop'
$cls = 'HKCU:\Software\Classes'
$blockedKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Shell Extensions\Blocked'
$classicKey = "$cls\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}"

# ---- 1. Custom entries (add / remove / enable / disable) ----------------------
$pwsh = (Get-Command pwsh.exe -ErrorAction SilentlyContinue).Source ?? 'powershell.exe'
$Custom = @(
    @{ Id = 'ClaudeHere'; Label = 'Open Claude here'; Icon = $pwsh
       Targets = @('Directory\shell', 'Directory\Background\shell')
       Command = "`"$pwsh`" -NoExit -WorkingDirectory `"%V`" -Command claude" }
    @{ Id = 'PwshHere'; Label = 'Open PowerShell here'; Icon = $pwsh
       Targets = @('Directory\shell', 'Directory\Background\shell')
       Command = "`"$pwsh`" -NoExit -WorkingDirectory `"%V`"" }
    @{ Id = 'EverythingHere'; Label = 'Search Everything here'; Icon = 'C:\Program Files\Everything\Everything.exe'
       Targets = @('Directory\shell', 'Directory\Background\shell', 'Drive\shell')
       Command = '"C:\Program Files\Everything\Everything.exe" -path "%V"' }
    @{ Id = 'CopyPath'; Label = 'Copy full path'; Icon = 'imageres.dll,-5302'
       Targets = @('*\shell', 'Directory\shell')
       Command = "$pwsh -NoProfile -WindowStyle Hidden -Command `"Set-Clipboard -Value '%1'`"" }
)

function Get-CustomState($c) {
    $p = "$cls\$($c.Targets[0])\$($c.Id)"
    if (-not (Test-Path $p)) { return 'not installed' }
    if ($null -ne (Get-ItemProperty $p -Name LegacyDisable -ErrorAction SilentlyContinue).LegacyDisable) { 'disabled' } else { 'enabled' }
}
function Install-Custom($c) {
    foreach ($t in $c.Targets) {
        $p = "$cls\$t\$($c.Id)"
        New-Item $p -Force | Out-Null
        Set-ItemProperty $p -Name '(default)' -Value $c.Label
        Set-ItemProperty $p -Name Icon -Value $c.Icon
        New-Item "$p\command" -Force | Out-Null
        Set-ItemProperty "$p\command" -Name '(default)' -Value $c.Command
    }
}
function Remove-Custom($c) { foreach ($t in $c.Targets) { Remove-Item "$cls\$t\$($c.Id)" -Recurse -Force -ErrorAction SilentlyContinue } }
function Set-CustomEnabled($c, [bool]$on) {
    foreach ($t in $c.Targets) {
        $p = "$cls\$t\$($c.Id)"
        if (-not (Test-Path $p)) { continue }
        if ($on) { Remove-ItemProperty $p -Name LegacyDisable -ErrorAction SilentlyContinue }
        else { New-ItemProperty $p -Name LegacyDisable -Value '' -PropertyType String -Force | Out-Null }
    }
}

# ---- 2. Existing shell extensions (third-party handlers) ----------------------
$HandlerRoots = 'HKLM:\SOFTWARE\Classes\*\shellex\ContextMenuHandlers',
                'HKLM:\SOFTWARE\Classes\AllFilesystemObjects\shellex\ContextMenuHandlers',
                'HKLM:\SOFTWARE\Classes\Directory\shellex\ContextMenuHandlers',
                'HKLM:\SOFTWARE\Classes\Directory\Background\shellex\ContextMenuHandlers',
                'HKLM:\SOFTWARE\Classes\Folder\shellex\ContextMenuHandlers'

function Get-Handlers {
    $seen = @{}
    foreach ($root in $HandlerRoots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        foreach ($k in Get-ChildItem -LiteralPath $root) {
            $clsid = (Get-ItemProperty -LiteralPath $k.PSPath).'(default)'
            if (-not $clsid) { $clsid = $k.PSChildName }
            if ($clsid -notmatch '^\{[0-9a-fA-F-]+\}$' -or $seen.ContainsKey($clsid)) { continue }
            $name = (Get-ItemProperty "HKLM:\SOFTWARE\Classes\CLSID\$clsid" -ErrorAction SilentlyContinue).'(default)'
            $seen[$clsid] = [pscustomobject]@{
                Name = if ($name) { $name } else { $k.PSChildName }
                Clsid = $clsid
                Blocked = [bool](Get-ItemProperty $blockedKey -Name $clsid -ErrorAction SilentlyContinue)
            }
        }
    }
    $seen.Values | Sort-Object Name
}
function Set-HandlerBlocked($clsid, [bool]$block) {
    if ($block) { New-Item $blockedKey -Force | Out-Null; New-ItemProperty $blockedKey -Name $clsid -Value '' -PropertyType String -Force | Out-Null }
    else { Remove-ItemProperty $blockedKey -Name $clsid -ErrorAction SilentlyContinue }
}

# ---- 3. Windows 11 classic menu -----------------------------------------------
function Test-Classic { Test-Path $classicKey }
function Set-Classic([bool]$on) {
    if ($on) { New-Item "$classicKey\InprocServer32" -Force | Out-Null; Set-ItemProperty "$classicKey\InprocServer32" -Name '(default)' -Value '' }
    else { Remove-Item $classicKey -Recurse -Force -ErrorAction SilentlyContinue }
}
function Restart-Explorer { Stop-Process -Name explorer -Force; Start-Sleep 1; if (-not (Get-Process explorer -ErrorAction SilentlyContinue)) { Start-Process explorer } }

# ---- UI -----------------------------------------------------------------------
function Pick($items, $prompt) {
    $n = Read-Host $prompt
    if ($n -match '^\d+$' -and [int]$n -ge 1 -and [int]$n -le $items.Count) { $items[[int]$n - 1] }
}

function Menu-Custom {
    while ($true) {
        Write-Host "`nCustom entries" -ForegroundColor Cyan
        for ($i = 0; $i -lt $Custom.Count; $i++) { '{0}. {1,-24} [{2}]' -f ($i + 1), $Custom[$i].Label, (Get-CustomState $Custom[$i]) }
        $c = Pick $Custom 'Number to change (blank = back)'
        if (-not $c) { return }
        switch (Get-CustomState $c) {
            'not installed' { Install-Custom $c; Write-Host 'Installed.' }
            'enabled'       { Set-CustomEnabled $c $false; Write-Host 'Disabled.' }
            'disabled'      { if ((Read-Host 'Enable (e) or remove (r)?') -eq 'r') { Remove-Custom $c; Write-Host 'Removed.' } else { Set-CustomEnabled $c $true; Write-Host 'Enabled.' } }
        }
    }
}
function Menu-Handlers {
    while ($true) {
        $h = @(Get-Handlers)
        Write-Host "`nShell extensions (toggle = block/unblock for this user)" -ForegroundColor Cyan
        for ($i = 0; $i -lt $h.Count; $i++) { '{0,2}. {1,-45} [{2}]' -f ($i + 1), $h[$i].Name, $(if ($h[$i].Blocked) { 'disabled' } else { 'enabled' }) }
        $x = Pick $h 'Number to toggle (blank = back)'
        if (-not $x) { return }
        Set-HandlerBlocked $x.Clsid (-not $x.Blocked)
    }
}

while ($true) {
    Write-Host "`n=== Context Menu Manager ===" -ForegroundColor Green
    Write-Host "1. Custom entries (Open Claude here, etc.)"
    Write-Host "2. Existing shell extensions (enable/disable)"
    Write-Host ("3. Classic Windows 10 style menu on Win11: {0}" -f $(if (Test-Classic) { 'ON' } else { 'OFF' }))
    Write-Host "4. Restart Explorer (applies changes)"
    Write-Host "q. Quit"
    switch (Read-Host 'Choose') {
        '1' { Menu-Custom }
        '2' { Menu-Handlers }
        '3' { Set-Classic (-not (Test-Classic)); Write-Host 'Toggled. Restart Explorer (option 4) to apply.' }
        '4' { Restart-Explorer }
        'q' { return }
    }
}

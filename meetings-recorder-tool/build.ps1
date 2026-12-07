[CmdletBinding()]
param(
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

if ($Clean) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue build, dist, '*.spec'
    Write-Host "Cleaned build artifacts."
}

$reqs = @('pyinstaller','pyaudiowpatch','imageio-ffmpeg','numpy')
foreach ($pkg in $reqs) {
    $line = (python -m pip show $pkg 2>$null | Select-String -Pattern '^Version:').Line
    if (-not $line) {
        Write-Host "Installing missing build dep: $pkg"
        python -m pip install --user -U $pkg
    }
}

Write-Host "Building MeetingTool.exe ..."
# transcribe.ps1 + md-to-docx.py are shared with the installer project; bundle them under resources/.
$res = Join-Path $PSScriptRoot '..\meetings-transcriber-installer\resources'
python -m PyInstaller `
    --noconfirm `
    --windowed `
    --onefile `
    --name "MeetingTool" `
    --collect-binaries imageio_ffmpeg `
    --collect-data imageio_ffmpeg `
    --add-data "$res\transcribe.ps1;resources" `
    --add-data "$res\md-to-docx.py;resources" `
    record_gui.py

$exe = Join-Path $PSScriptRoot 'dist\MeetingTool.exe'
if (Test-Path $exe) {
    Write-Host ("Build OK: {0}  ({1:N1} MB)" -f $exe, ((Get-Item $exe).Length / 1MB))
} else {
    Write-Error "Build failed - no exe at $exe"
}

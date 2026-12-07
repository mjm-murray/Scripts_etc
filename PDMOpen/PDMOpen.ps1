# Handler for pdmopen: links created by PDM_Links.html. Opens the file with its default app (SolidWorks for SLDPRT/SLDASM/SLDDRW).
# Only whitelisted file types are opened, so a web page can't use this to launch arbitrary programs.
param([string]$Url)

Add-Type -AssemblyName System.Windows.Forms
$allowed = '.sldprt','.sldasm','.slddrw','.sldlfp','.sldblk','.sldftp','.sldwld','.slddrt','.step','.stp','.igs','.iges','.x_t','.x_b','.sat','.stl','.3mf','.dxf','.dwg','.pdf','.edrw','.eprt','.easm'

$m = [regex]::Match($Url, '[?&]p=([^&]+)')
if (-not $m.Success) { exit 1 }
$path = [uri]::UnescapeDataString($m.Groups[1].Value)

$ext = [IO.Path]::GetExtension($path).ToLower()
if ($allowed -notcontains $ext) {
    [void][Windows.Forms.MessageBox]::Show("Blocked file type '$ext':`n$path", 'PDM Open')
    exit 1
}
if (-not (Test-Path -LiteralPath $path)) {
    [void][Windows.Forms.MessageBox]::Show("File not found:`n$path`n`nIs the PDM vault view mounted and are you logged in?", 'PDM Open')
    exit 1
}
Start-Process -FilePath $path

# PDM Links - searchable list of SolidWorks PDM files; double-click to open (SLDPRT, SLDASM, SLDDRW, anything).
# A link can be a vault path (C:\Vault\...\part.SLDPRT) or a PDM URL (conisio://Vault/documents?documentid=1&objecttype=1).
# Data is stored in PDM_Links.csv next to this script (opens fine in any spreadsheet or Notepad).
# Run: double-click PDM_Links.cmd, or  powershell -ExecutionPolicy Bypass -STA -File PDM_Links.ps1

if ([Threading.Thread]::CurrentThread.GetApartmentState() -ne 'STA') {
    Start-Process powershell -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-STA','-WindowStyle','Hidden','-File',"`"$PSCommandPath`""
    return
}
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$DataFile = Join-Path $PSScriptRoot 'PDM_Links.csv'
$script:Items = [System.Collections.ArrayList]::new()
if (Test-Path $DataFile) { Import-Csv $DataFile | ForEach-Object { [void]$script:Items.Add($_) } }

function Save-Items { @($script:Items) | Export-Csv $DataFile -NoTypeInformation -Encoding UTF8 }

$form = New-Object Windows.Forms.Form -Property @{ Text = 'PDM Links'; Size = '900,550'; StartPosition = 'CenterScreen'; Font = 'Segoe UI,10' }

$filter = New-Object Windows.Forms.TextBox -Property @{ Dock = 'Top' }
$lv = New-Object Windows.Forms.ListView -Property @{ Dock = 'Fill'; View = 'Details'; FullRowSelect = $true; GridLines = $true; MultiSelect = $false }
[void]$lv.Columns.Add('Name', 250); [void]$lv.Columns.Add('Link', 450); [void]$lv.Columns.Add('Notes', 170)
$bar = New-Object Windows.Forms.FlowLayoutPanel -Property @{ Dock = 'Bottom'; Height = 42; Padding = '6,6,0,0' }
$form.Controls.AddRange(@($lv, $bar, $filter))

function Refresh-List {
    $lv.Items.Clear()
    $f = $filter.Text
    foreach ($it in $script:Items) {
        if (-not $f -or ("$($it.Name) $($it.Link) $($it.Notes)" -like "*$f*")) {
            $row = New-Object Windows.Forms.ListViewItem($it.Name)
            [void]$row.SubItems.Add($it.Link); [void]$row.SubItems.Add($it.Notes)
            $row.Tag = $it
            [void]$lv.Items.Add($row)
        }
    }
}
function Get-Sel { if ($lv.SelectedItems.Count) { $lv.SelectedItems[0].Tag } }

function Open-Sel {
    $it = Get-Sel; if (-not $it) { return }
    try { Start-Process -FilePath $it.Link -ErrorAction Stop }
    catch { [void][Windows.Forms.MessageBox]::Show("Could not open:`n$($it.Link)`n`n$($_.Exception.Message)`n`nFor vault paths, make sure you are logged into the PDM vault.", 'PDM Links') }
}

function Edit-Item($it) {
    $new = -not $it
    if ($new) { $it = [pscustomobject]@{ Name = ''; Link = ''; Notes = '' } }
    $d = New-Object Windows.Forms.Form -Property @{ Text = $(if ($new) { 'Add link' } else { 'Edit link' }); Size = '620,200'; StartPosition = 'CenterParent'; FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false; Font = 'Segoe UI,10' }
    $boxes = @{}; $y = 15
    foreach ($n in 'Name','Link','Notes') {
        $d.Controls.Add((New-Object Windows.Forms.Label -Property @{ Text = $n; Left = 10; Top = $y + 3; Width = 55 }))
        $t = New-Object Windows.Forms.TextBox -Property @{ Left = 70; Top = $y; Width = 520; Text = $it.$n }
        $d.Controls.Add($t); $boxes[$n] = $t; $y += 35
    }
    $ok = New-Object Windows.Forms.Button -Property @{ Text = 'OK'; Left = 430; Top = 120; DialogResult = 'OK' }
    $cancel = New-Object Windows.Forms.Button -Property @{ Text = 'Cancel'; Left = 515; Top = 120; DialogResult = 'Cancel' }
    $d.Controls.AddRange(@($ok, $cancel)); $d.AcceptButton = $ok; $d.CancelButton = $cancel
    if ($d.ShowDialog($form) -ne 'OK') { return }
    $link = $boxes.Link.Text.Trim(' ', '"')
    if (-not $link) { return }
    $name = $boxes.Name.Text.Trim()
    if (-not $name) { $name = if ($link -like 'conisio://*') { $link } else { Split-Path $link -Leaf } }
    $it.Name = $name; $it.Link = $link; $it.Notes = $boxes.Notes.Text
    if ($new) { [void]$script:Items.Add($it) }
    Save-Items; Refresh-List
}

function Add-Btn($text, $action) {
    $b = New-Object Windows.Forms.Button -Property @{ Text = $text; AutoSize = $true }
    $b.Add_Click($action); $bar.Controls.Add($b)
}
Add-Btn 'Open' { Open-Sel }
Add-Btn 'Add' { Edit-Item $null }
Add-Btn 'Add from clipboard' {
    $c = [Windows.Forms.Clipboard]::GetText().Trim(" `t`r`n`"")
    if (-not $c) { return }
    $name = if ($c -like 'conisio://*') { '' } else { Split-Path $c -Leaf }
    $it = [pscustomobject]@{ Name = $name; Link = $c; Notes = '' }
    [void]$script:Items.Add($it); Save-Items; Refresh-List; Edit-Item $it
}
Add-Btn 'Edit' { $it = Get-Sel; if ($it) { Edit-Item $it } }
Add-Btn 'Delete' {
    $it = Get-Sel
    if ($it -and [Windows.Forms.MessageBox]::Show("Delete '$($it.Name)'?", 'PDM Links', 'YesNo') -eq 'Yes') {
        $script:Items.Remove($it); Save-Items; Refresh-List
    }
}
Add-Btn 'Copy link' { $it = Get-Sel; if ($it) { [Windows.Forms.Clipboard]::SetText($it.Link) } }

$filter.Add_TextChanged({ Refresh-List })
$lv.Add_DoubleClick({ Open-Sel })
$lv.Add_KeyDown({ if ($_.KeyCode -eq 'Enter') { Open-Sel } })

Refresh-List
[void]$form.ShowDialog()

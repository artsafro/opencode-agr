param([string]$Root = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'OpenCode'))
$ErrorActionPreference = "Stop"
$desktop = [Environment]::GetFolderPath('Desktop')
$icon = Join-Path $env:LOCALAPPDATA 'Programs\ai.opencode.desktop\opencode-desktop.exe'
$shell = New-Object -ComObject WScript.Shell
foreach ($name in 'opencode-agr','opencode-maxviz') {
    $folder = Join-Path $Root $name
    $cmd = if ($name -eq 'opencode-agr') {'Open-AGR.cmd'} else {'Open-MaxViz.cmd'}
    $target = Join-Path $folder $cmd
    if (!(Test-Path -LiteralPath $target -PathType Leaf)) { throw "Missing $target" }
    $path = Join-Path $desktop ($name + '.lnk')
    if (Test-Path -LiteralPath $path) { Write-Output "Already exists $path"; continue }
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $target
    $shortcut.WorkingDirectory = $folder
    if (Test-Path -LiteralPath $icon) { $shortcut.IconLocation = "$icon,0" }
    $shortcut.Save()
}

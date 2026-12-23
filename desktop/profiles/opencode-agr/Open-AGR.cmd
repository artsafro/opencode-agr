@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "OC_MODE=%~1"
powershell.exe -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference='Stop';" ^
  "$root=(Get-Location).Path;" ^
  "$cli=Get-ChildItem -Path ($env:APPDATA+'/rune-opencode.stable/cli/*/opencode-cli.exe') -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1 -ExpandProperty FullName;" ^
  "if (!$cli) {$cli=Join-Path $env:LOCALAPPDATA 'Programs/ai.opencode.desktop/resources/opencode-cli.exe'};" ^
  "if (!(Test-Path -LiteralPath $cli)) {throw 'OpenCode Desktop CLI missing'};" ^
  "$deadline=(Get-Date).AddSeconds(90);" ^
  "do { $list=(& $cli mcp list | Out-String);" ^
  "if ($list -match 'agrcore\s+connected' -and $list -match 'agrtools\s+connected' -and $list -match 'workspace\s+connected' -and $list -match 'maxviz\s+connected' -and $list -match 'blender\s+connected' -and $list -match 'autocad\s+connected' -and $list -match 'revit\s+connected' -and $list -match 'rizomuv\s+connected') {" ^
  "$agents=(& $cli debug agents | Out-String | ConvertFrom-Json);" ^
  "if ($agents.id -contains 'agr-pilot') {" ^
  "Write-Output $list;" ^
  "if ($env:OC_MODE -ne '--check') {Start-Process ('opencode://open-project?directory=' + [uri]::EscapeDataString($root))}; exit 0 } };" ^
  "Start-Sleep -Seconds 2 } while ((Get-Date) -lt $deadline); Write-Output $list; throw 'Check agr-pilot agent and MCP status'"
if errorlevel 1 (
  if /i not "%~1"=="--check" pause
  exit /b 1
)
exit /b 0

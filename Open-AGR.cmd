@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -Command "$cli = Join-Path $env:LOCALAPPDATA 'Programs/ai.opencode.desktop/resources/opencode-cli.exe'; $deadline = (Get-Date).AddSeconds(45); do { $list = (& $cli mcp list | Out-String); if ($list -match 'agrpilot\s+connected' -and $list -match 'agrtools\s+connected') { Write-Output $list; exit 0 }; Start-Sleep -Seconds 2 } while ((Get-Date) -lt $deadline); Write-Output $list; exit 1"
if errorlevel 1 exit /b 1
if /i "%~1"=="--check" exit /b 0
powershell.exe -NoProfile -Command "Start-Process ('opencode://open-project?directory=' + [uri]::EscapeDataString((Get-Location).Path))"

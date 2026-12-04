@echo off
setlocal
set "BLENDER_USER_RESOURCES=%~dp0..\..\modules\blender-profile"
set "BLENDER_USER_SCRIPTS=%BLENDER_USER_RESOURCES%\scripts"
set "BLENDER_USER_CONFIG=%BLENDER_USER_RESOURCES%\config"
set "BLENDER_MCP_DISABLE_TELEMETRY=1"
"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe" --factory-startup --disable-autoexec --offline-mode --addons blender_mcp --python "%~dp0review_scene.py"

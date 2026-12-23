@echo off
setlocal
cd /d "%~dp0" || exit /b 1
"@@PILOT@@\.venv\Scripts\python.exe" -BI -X utf8 ".opencode\revisions.py" %*
set "result=%errorlevel%"
if "%~1"=="" pause
exit /b %result%

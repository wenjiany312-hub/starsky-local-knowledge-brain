@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
uv run --offline --no-project --no-config --python 3.12 python -I recover.py
if errorlevel 1 echo Recovery incomplete. Check the message above.
pause

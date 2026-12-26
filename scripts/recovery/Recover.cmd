@echo off
setlocal
cd /d "%~dp0" || exit /b 1
uv run --offline --no-project --no-config --python 3.12 python -I -X utf8 recover.py
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" echo Recovery incomplete. Check the message above.
pause
exit /b %RESULT%

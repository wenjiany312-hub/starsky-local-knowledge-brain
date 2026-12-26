@echo off
set "PYTHON_CMD="
set "PYTHONW_CMD="

call :try_py "%~dp0.venv\Scripts\python.exe" "%~dp0.venv\Scripts\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py

if exist "%APPDATA%\uv\python\" (
    for /d %%D in ("%APPDATA%\uv\python\cpython-*-windows-x86_64-none") do (
        if "%PYTHON_CMD%"=="" call :try_py "%%D\python.exe" "%%D\pythonw.exe"
    )
)
if not "%PYTHON_CMD%"=="" goto :found_py

call :try_py "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py
call :try_py "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py
call :try_py "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" "%LOCALAPPDATA%\Programs\Python\Python310\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py
call :try_py "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py
call :try_py "C:\Python312\python.exe" "C:\Python312\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py
call :try_py "C:\Python311\python.exe" "C:\Python311\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py
call :try_py "C:\Python310\python.exe" "C:\Python310\pythonw.exe"
if not "%PYTHON_CMD%"=="" goto :found_py

where python >nul 2>nul
if %errorlevel% equ 0 (
    python -c "import sys" >nul 2>nul
    if %errorlevel% equ 0 (
        python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
        if %errorlevel% equ 0 (
            set "PYTHON_CMD=python"
            set "PYTHONW_CMD=pythonw"
            goto :found_py
        )
    )
)

goto :found_py

:try_py
if not "%PYTHON_CMD%"=="" goto :eof
if not exist "%~1" goto :eof
"%~1" -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if errorlevel 1 goto :eof
set "PYTHON_CMD=%~1"
if exist "%~2" (
    set "PYTHONW_CMD=%~2"
) else (
    set "PYTHONW_CMD=%~1"
)
goto :eof

:found_py
if "%PYTHONW_CMD%"=="" if not "%PYTHON_CMD%"=="" (
    set "PYTHONW_CMD=%PYTHON_CMD%"
)

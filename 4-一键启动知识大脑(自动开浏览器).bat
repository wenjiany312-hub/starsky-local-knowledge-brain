@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 4-一键启动知识大脑
echo ===============================================================
echo   正在启动星空本地知识大脑 Web 服务...
echo ===============================================================

call "%~dp0detect_py.bat"

if "%PYTHON_CMD%"=="" (
    echo [错误] 未检测到 Python 运行环境，请先运行【1-一键安装环境(双击我).bat】！
    pause
    exit /b 1
)

if not "%PYTHONW_CMD%"=="" (
    start "" "%PYTHONW_CMD%" "%~dp0launcher_service.py"
) else (
    start "" "%PYTHON_CMD%" "%~dp0launcher_service.py"
)

echo 正在等待本地服务就绪（最多约 20 秒）...
set READY=0
for /L %%i in (1,1,20) do (
    if "!READY!"=="0" (
        timeout /t 1 /nobreak >nul
        "%PYTHON_CMD%" "%~dp0launcher_service.py" --check-ready >nul 2>nul
        if !errorlevel! equ 0 set READY=1
    )
)

if "!READY!"=="1" (
    echo [成功] 服务已启动，浏览器应已自动打开 http://localhost:8000
    timeout /t 2 /nobreak >nul
    exit /b 0
)

echo.
echo [失败] 服务没有在 20 秒内就绪。
echo 下面是 launcher_debug.log 的内容（没有日志通常表示依赖未装好）：
echo ---------------------------------------------------------------
if exist "%~dp0launcher_debug.log" (
    type "%~dp0launcher_debug.log"
    start "" notepad.exe "%~dp0launcher_debug.log"
) else (
    echo 未找到 launcher_debug.log。请先运行【1-一键安装环境】。
)
echo ---------------------------------------------------------------
pause

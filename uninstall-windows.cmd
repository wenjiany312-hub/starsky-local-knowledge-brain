@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 星空本地知识大脑 · Windows 卸载程序

set "APP_NAME=星空知识大脑"
set "DATA_DIR=%LOCALAPPDATA%\StarskyBrain"
if defined STARSKY_DATA_DIR set "DATA_DIR=%STARSKY_DATA_DIR%"

set "PURGE_DATA=0"
set "AUTO_YES=0"
:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--purge-data" set "PURGE_DATA=1"
if /I "%~1"=="--yes" set "AUTO_YES=1"
shift
goto parse_args
:args_done

for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do set "DESKTOP_DIR=%%D"
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Programs')"`) do set "START_PROGRAMS=%%P"

set "DESKTOP_LNK=%DESKTOP_DIR%\%APP_NAME%.lnk"
set "START_DIR=%START_PROGRAMS%\%APP_NAME%"

echo ==================================================================
echo   星空本地知识大脑 · Windows 卸载程序
echo ==================================================================
echo 将移除桌面快捷方式：%DESKTOP_LNK%
echo 将移除开始菜单目录：%START_DIR%
if "!PURGE_DATA!"=="1" (
    echo [警告] 已指定 --purge-data，将同时删除用户数据目录：%DATA_DIR%
) else (
    echo [安全保留] 默认保留你的配置、索引与便签：%DATA_DIR%
)
echo.

if "!AUTO_YES!"=="0" (
    set /p "CONFIRM=确认卸载？输入 Y 确认，其它键取消: "
    if /I not "!CONFIRM!"=="Y" (
        echo 已取消卸载。
        pause
        exit /b 0
    )
)

REM 1. 尝试优雅结束 runtime.json 记录的运行实例（避免在 if 括号块内嵌套 PowerShell 括号）
if not exist "%DATA_DIR%\runtime.json" goto skip_stop_runtime
powershell -NoProfile -Command "$f='%DATA_DIR%\runtime.json'; if (Test-Path $f) { try { $j = Get-Content $f -Raw | ConvertFrom-Json; if ($j.pid) { Stop-Process -Id $j.pid -ErrorAction SilentlyContinue } } catch {}; Remove-Item $f -Force -ErrorAction SilentlyContinue }"
:skip_stop_runtime

REM 2. 移除桌面与开始菜单快捷方式
if exist "%DESKTOP_LNK%" (
    del /f /q "%DESKTOP_LNK%"
    echo [OK] 已移除桌面快捷方式
)
if exist "%START_DIR%" (
    rmdir /s /q "%START_DIR%"
    echo [OK] 已移除开始菜单快捷方式
)

REM 3. 默认保留用户数据目录
if "!PURGE_DATA!"=="1" (
    if exist "%DATA_DIR%" (
        rmdir /s /q "%DATA_DIR%"
        echo [OK] 已删除用户数据目录：%DATA_DIR%
    )
) else (
    echo [已保留] 用户数据目录未被删除：%DATA_DIR%
    echo          如需彻底清除数据，可手动删除该目录或带 --purge-data 运行本脚本。
)

echo ==================================================================
echo   卸载完成。
echo ==================================================================
if "!AUTO_YES!"=="0" pause
exit /b 0

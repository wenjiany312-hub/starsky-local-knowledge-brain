@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 星空本地知识大脑 · Windows 一键安装

echo ==================================================================
echo   星空本地知识大脑 · Windows 一键部署与桌面图标安装
echo ==================================================================
echo [工作目录] %~dp0
echo.

set "SKIP_MODEL=0"
set "NO_STARTMENU=0"
:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--skip-model" set "SKIP_MODEL=1"
if /I "%~1"=="--no-startmenu" set "NO_STARTMENU=1"
shift
goto parse_args
:args_done

REM --- [1/4] 优先检测或安装 uv，失败回落本机 Python 3.11-3.13 ---
set "UV_CMD="
for /f "delims=" %%i in ('where uv 2^>nul') do (
    if not defined UV_CMD set "UV_CMD=%%i"
)
if not defined UV_CMD (
    if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_CMD=%USERPROFILE%\.local\bin\uv.exe"
)
if not defined UV_CMD (
    if exist "%LOCALAPPDATA%\uv\uv.exe" set "UV_CMD=%LOCALAPPDATA%\uv\uv.exe"
)
if not defined UV_CMD (
    if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV_CMD=%USERPROFILE%\.cargo\bin\uv.exe"
)

if not defined UV_CMD (
    echo [1/4] 未检测到 uv，正在尝试自动安装 uv...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "try { irm https://astral.sh/uv/install.ps1 | iex } catch { exit 1 }"
    if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_CMD=%USERPROFILE%\.local\bin\uv.exe"
    if not defined UV_CMD (
        if exist "%LOCALAPPDATA%\uv\uv.exe" set "UV_CMD=%LOCALAPPDATA%\uv\uv.exe"
    )
    if not defined UV_CMD (
        for /f "delims=" %%i in ('where uv 2^>nul') do (
            if not defined UV_CMD set "UV_CMD=%%i"
        )
    )
)

if defined UV_CMD (
    echo [1/4] 已定位 uv: !UV_CMD!
    echo [2/4] 正在通过 uv 准备 Python 3.12 与隔离环境（.venv）...
    "!UV_CMD!" python install 3.12 >nul 2>nul
    if exist "%~dp0uv.lock" (
        "!UV_CMD!" sync --frozen --python 3.12
        if !errorlevel! neq 0 (
            echo [提示] 锁定同步未通过，尝试常规 uv sync...
            "!UV_CMD!" sync --python 3.12
        )
    ) else (
        "!UV_CMD!" sync --python 3.12
    )
    if !errorlevel! neq 0 (
        echo [警告] uv 依赖同步失败，尝试回落到本机 Python 安装...
        goto fallback_python
    )
    goto venv_ready
)

:fallback_python
echo [1/4] 正在探测本机 Python 3.11 / 3.12 / 3.13...
call "%~dp0detect_py.bat"
if "%PYTHON_CMD%"=="" (
    echo [错误] 未检测到 uv 或本机 Python 3.11+。请安装 Python 3.12（勾选 Add python.exe to PATH）后重试。
    pause
    exit /b 1
)
echo [2/4] 正在创建 .venv 并安装依赖...
if not exist "%~dp0.venv\Scripts\python.exe" (
    "%PYTHON_CMD%" -m venv "%~dp0.venv"
)
"%~dp0.venv\Scripts\python.exe" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"%~dp0.venv\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if !errorlevel! neq 0 (
    echo [提示] 清华源未完成，回落 PyPI 官方源重试...
    "%~dp0.venv\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt"
    if !errorlevel! neq 0 (
        echo [错误] 依赖安装失败，请检查网络连接后重试。
        pause
        exit /b 1
    )
)

:venv_ready
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "!VENV_PY!" (
    echo [错误] 未找到 .venv\Scripts\python.exe，安装未完成。
    pause
    exit /b 1
)

REM --- [3/4] 可选预下载本地向量模型 ---
if "!SKIP_MODEL!"=="0" (
    echo [3/4] 正在预载本地向量模型 BAAI/bge-small-zh-v1.5（约 90MB，可用 --skip-model 跳过）...
    set "HF_ENDPOINT=https://hf-mirror.com"
    "!VENV_PY!" "%~dp0prefetch_model.py"
    if !errorlevel! neq 0 (
        echo [提示] 镜像下载未完成，尝试官方源回落...
        set "HF_ENDPOINT=https://huggingface.co"
        "!VENV_PY!" "%~dp0prefetch_model.py"
        if !errorlevel! neq 0 (
            echo [提示] 本地向量模型暂未预载，不影响纯本地 SQLite FTS5 极速直搜。
        )
    )
) else (
    echo [3/4] 已按 --skip-model 跳过本地向量模型预载。
)

REM --- [4/4] 生成图标并创建桌面与开始菜单无黑框快捷方式 ---
echo [4/4] 正在生成桌面与开始菜单快捷方式（全程无黑框 pythonw.exe 启动）...
if not exist "%~dp0assets\brain.ico" (
    "!VENV_PY!" "%~dp0scripts\build_icons.py" --sync-root-ico
)

if "!NO_STARTMENU!"=="1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\create_windows_shortcut.ps1" -ProjectDir "%~dp0." -NoStartMenu
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\create_windows_shortcut.ps1" -ProjectDir "%~dp0."
)
if !errorlevel! neq 0 (
    echo [警告] 快捷方式创建失败，你仍可手动运行 .venv\Scripts\pythonw.exe launcher_service.py 启动。
)

echo.
"!VENV_PY!" "%~dp0doctor.py"

echo.
echo ==================================================================
echo   [完成] 星空本地知识大脑安装就绪！
echo   请直接双击桌面 [星空知识大脑] 图标无黑框启动。
echo   用户配置、索引与便签默认独立保存在: !LOCALAPPDATA!\StarskyBrain
echo ==================================================================
pause
exit /b 0

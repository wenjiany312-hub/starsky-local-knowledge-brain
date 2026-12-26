@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 1-一键安装运行环境
echo ===============================================================
echo   星空本地私有知识大脑 · Python 依赖运行环境一键安装
echo ===============================================================
echo.

call "%~dp0detect_py.bat"

if "%PYTHON_CMD%"=="" (
    echo ===============================================================
    echo [错误] 未检测到 Python 3.10 或更高版本！
    echo.
    echo 请安装 Python 3.10 / 3.11 / 3.12 的 64 位官方包，
    echo 安装时务必勾选最下方的 [Add python.exe to PATH]。
    echo.
    echo 正在打开 Python 3.12 官方安装包下载页...
    start https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe
    echo ===============================================================
    pause
    exit /b 1
)

echo [已定位 Python]: %PYTHON_CMD%
echo.

if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [1/4] 正在构建项目专属虚拟环境 (.venv)...
    "%PYTHON_CMD%" -m venv "%~dp0.venv"
    if exist "%~dp0.venv\Scripts\python.exe" (
        echo [OK] 专属虚拟环境构建成功。
    ) else (
        echo [提示] 虚拟环境创建失败，将尝试直接使用系统 Python。
    )
) else (
    echo [OK] 专属虚拟环境 (.venv) 已就绪
)

if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYTHON_CMD=%~dp0.venv\Scripts\python.exe"
    if exist "%~dp0.venv\Scripts\pythonw.exe" set "PYTHONW_CMD=%~dp0.venv\Scripts\pythonw.exe"
)

echo.
echo [2/4] 正在升级 pip...
"%PYTHON_CMD%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.
echo [3/4] 正在安装核心依赖（清华大学镜像）...
"%PYTHON_CMD%" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
set "PIP_ERR=!errorlevel!"
if not "!PIP_ERR!"=="0" (
    echo [提示] 清华源安装未完全成功，改用官方源重试...
    "%PYTHON_CMD%" -m pip install -r "%~dp0requirements.txt"
    set "PIP_ERR=!errorlevel!"
)

if not "!PIP_ERR!"=="0" (
    echo [错误] 依赖安装失败。请检查网络，或安装 Visual C++ 运行库后重试。
    pause
    exit /b 1
)

echo.
echo [4/4] 正在预下载本地向量模型（约 90MB，仅第一次需要网络）...
"%PYTHON_CMD%" "%~dp0prefetch_model.py"
set "MDL_ERR=!errorlevel!"

echo.
echo ===============================================================
if "!MDL_ERR!"=="0" (
    echo   [成功] 运行环境与向量模型都已就绪。
) else (
    echo   [部分成功] 依赖已安装，但模型预下载未完成。
    echo   有网络时请再运行一次本脚本，或在建库时自动重试。
)
echo   下一步：双击【2-编辑配置】填入 API Key（知识目录可先留空）
echo   然后双击【4-一键启动知识大脑】
echo ===============================================================
pause

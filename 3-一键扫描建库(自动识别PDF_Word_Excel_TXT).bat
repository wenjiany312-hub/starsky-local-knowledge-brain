@echo off
cd /d "%~dp0"
title 3-一键扫描建库与更新知识库
echo ===============================================================
echo   正在准备扫描指定文档并构建本地向量索引...
echo   说明：这是全量重建，不是增量追加。
echo   第一次若尚未预下载模型，需要联网下载约 90MB。
echo ===============================================================
echo.

call "%~dp0detect_py.bat"

if "%PYTHON_CMD%"=="" (
    echo [错误] 未检测到 Python 运行环境，请先运行【1-一键安装环境(双击我).bat】！
    pause
    exit /b 1
)

"%PYTHON_CMD%" "%~dp0indexer.py"
pause

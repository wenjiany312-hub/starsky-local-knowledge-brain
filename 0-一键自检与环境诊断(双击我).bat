@echo off
cd /d "%~dp0"
title 0-星空本地知识大脑一键环境自检与诊断
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0doctor.ps1"
echo.
echo 请查看上方自检诊断报告。
pause

@echo off
cd /d "%~dp0"
title 2-编辑配置文件
echo 正在打开 config.ini 配置文件...
echo 请在记事本中填入您的本地知识文件夹路径与 API Key，保存后关闭即可。
notepad.exe "%~dp0config.ini"
exit

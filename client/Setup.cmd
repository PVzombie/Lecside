@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3.9 -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install -r requirements-lock.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" fetch_small_model.py
if errorlevel 1 goto failed
".venv\Scripts\python.exe" prepare.py
if errorlevel 1 goto failed
echo 安装完成。双击同一文件夹中的“Lecside · 课畔”快捷方式即可打开。
pause
exit /b 0
:failed
echo 安装未完成，请检查上方提示和网络连接。
pause
exit /b 1

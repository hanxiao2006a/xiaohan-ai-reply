@echo off
chcp 65001 >nul
cd /d %~dp0
where python >nul 2>nul
if errorlevel 1 (
  echo 未找到 Python，请先安装 Python 3.10+（python.org），安装时勾选 Add to PATH。
  pause
  exit /b 1
)
if not exist .venv (
  python -m venv .venv
)
.venv\Scripts\pip install -q -r requirements.txt
echo 启动晓寒AI回复系统… 浏览器打开 http://127.0.0.1:8765/
.venv\Scripts\python app.py --port 8765
pause

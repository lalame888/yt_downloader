@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo 找不到 Python。請先安裝 Python 3.11 或以上，並勾選 Add python.exe to PATH。
  pause
  exit /b 1
)
python -u -c "import sys; from media_tools import ensure_runtime; sys.exit(ensure_runtime())"
if errorlevel 1 (
  echo.
  echo 環境尚未就緒，程式沒有開啟。
  pause
  exit /b 1
)
start "" pythonw "%~dp0yt_downloader.py"

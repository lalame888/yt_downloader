@echo off
cd /d "%~dp0"
python build_release.py
if errorlevel 1 pause

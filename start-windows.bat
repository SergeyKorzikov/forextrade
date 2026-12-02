@echo off
cd /d "%~dp0"
py -3 app.py
if errorlevel 1 (
  echo.
  echo Python 3.10+ is required. See README.md.
  pause
)

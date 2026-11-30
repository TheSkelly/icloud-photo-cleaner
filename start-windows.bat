@echo off
REM Double-click this file on Windows to start iCloud Photo Cleaner.
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting things up, about a minute...
  py -3 -m venv .venv || (echo Please install Python 3 from python.org first. & pause & exit /b 1)
  .venv\Scripts\pip install -q -r requirements.txt
)
.venv\Scripts\python -m photocleaner
pause

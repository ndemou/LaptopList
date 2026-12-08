@echo off
setlocal
cd /d "%~dp0"
set "bundled=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%bundled%" (
  "%bundled%" -B app.py --open
) else (
  py -3 -B app.py --open
)
if errorlevel 1 pause


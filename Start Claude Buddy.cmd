@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  call "%~dp0Install.cmd"
  exit /b
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run.pyw" %*

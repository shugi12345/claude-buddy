@echo off
rem Set up Claude Buddy from a downloaded copy of the source (the Setup.exe installer does the same).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\bootstrap.ps1" -AppDir "%~dp0." -Shortcuts -Launch

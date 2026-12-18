@echo off
rem Builds dist\ClaudeBuddy-Setup-<version>.exe (needs Inno Setup 6: winget install JRSoftware.InnoSetup)
cd /d "%~dp0"
set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (echo Inno Setup 6 not found. Install it: winget install JRSoftware.InnoSetup & exit /b 1)
"%ISCC%" /Q ClaudeBuddy.iss

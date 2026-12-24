@echo off
chcp 65001 >nul
title Local AI Installer
setlocal
rem Starts install.ps1 from this folder. Flags are passed through, e.g.: Install.bat -Preset Full
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "ERR=%ERRORLEVEL%"
echo.
rem Pause only when started by double-click, so the window stays open until the user reads the result.
echo %cmdcmdline% | find /i "%~nx0" >nul
if not errorlevel 1 pause
endlocal & exit /b %ERR%

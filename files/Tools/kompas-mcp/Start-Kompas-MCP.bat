@echo off
setlocal
title KOMPAS-3D MCP (mcpo, port 8088)
rem Folder of this file (normally C:\AI\Tools\kompas-mcp)
set "KOMPAS_DIR=%~dp0"
if "%KOMPAS_DIR:~-1%"=="\" set "KOMPAS_DIR=%KOMPAS_DIR:~0,-1%"
rem Safety: arbitrary Python scripts in KOMPAS stay disabled.
set "KOMPAS_ALLOW_SCRIPTS="

if not exist "%KOMPAS_DIR%\.venv\Scripts\mcpo.exe" (
    echo [!] mcpo is not installed in %KOMPAS_DIR%\.venv. Run install.ps1 -WithKompas.
    pause
    exit /b 1
)

netstat -ano | findstr /r /c:":8088 .*LISTENING" >nul
if not errorlevel 1 (
    echo [*] KOMPAS-3D MCP is already running on port 8088.
    exit /b 0
)

echo [*] Starting KOMPAS-3D MCP bridge (mcpo) on port 8088 ...
echo     Open WebUI connects to http://host.docker.internal:8088
echo     Close this window or run Stop-Kompas-MCP.bat to stop it.
cd /d "%KOMPAS_DIR%"
"%KOMPAS_DIR%\.venv\Scripts\mcpo.exe" --host 0.0.0.0 --port 8088 --api-key local -- "%KOMPAS_DIR%\.venv\Scripts\python.exe" "%KOMPAS_DIR%\server.py"
endlocal
exit /b %ERRORLEVEL%

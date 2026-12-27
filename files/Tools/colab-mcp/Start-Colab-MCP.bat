@echo off
setlocal
title Colab MCP (Streamable HTTP, port 8091)
rem Folder of this file (normally C:\AI\Tools\colab-mcp)
set "COLAB_DIR=%~dp0"
if "%COLAB_DIR:~-1%"=="\" set "COLAB_DIR=%COLAB_DIR:~0,-1%"

if not exist "%COLAB_DIR%\.venv\Scripts\python.exe" (
    echo [!] Python venv not found in %COLAB_DIR%\.venv. Run install.ps1 -WithColabMCP.
    pause
    exit /b 1
)

netstat -ano | findstr /r /c:":8091 .*LISTENING" >nul
if not errorlevel 1 (
    echo [*] Colab MCP is already running on port 8091.
    exit /b 0
)

rem Local addresses bypass the system proxy, if one is set.
set "NO_PROXY=127.0.0.1,localhost"
set "no_proxy=127.0.0.1,localhost"

echo [*] Starting Colab MCP on port 8091 ...
echo     Goose connects to http://127.0.0.1:8091/mcp
echo     Close this window or run Stop-Colab-MCP.bat to stop it.
cd /d "%COLAB_DIR%"
if /i "%~1"=="--background" (
    start "Colab MCP" /min "%COLAB_DIR%\.venv\Scripts\python.exe" "%COLAB_DIR%\http_server.py"
    exit /b 0
)
"%COLAB_DIR%\.venv\Scripts\python.exe" "%COLAB_DIR%\http_server.py"
endlocal
exit /b %ERRORLEVEL%

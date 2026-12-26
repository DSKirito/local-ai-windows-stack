@echo off
chcp 65001 >nul
rem Folder of this file (normally C:\AI\Tools\pc-voice-control)
set "TOOL_DIR=%~dp0"
if "%TOOL_DIR:~-1%"=="\" set "TOOL_DIR=%TOOL_DIR:~0,-1%"
cd /d "%TOOL_DIR%"

netstat -ano | findstr /r /c:":8090 .*LISTENING" >nul
if not errorlevel 1 (
    echo [*] PC voice control is already running on port 8090.
    start "" http://127.0.0.1:8090
    exit /b 0
)

if not exist "%TOOL_DIR%\.venv\Scripts\python.exe" (
    echo [!] Python not found: %TOOL_DIR%\.venv\Scripts\python.exe
    echo     Run Install.bat -WithPCVoiceControl first.
    pause
    exit /b 1
)

echo [*] Starting PC voice control on http://127.0.0.1:8090 ...
start "PC-Voice-Control" /min "%TOOL_DIR%\.venv\Scripts\python.exe" "%TOOL_DIR%\server.py"
timeout /t 3 /nobreak >nul
start "" http://127.0.0.1:8090

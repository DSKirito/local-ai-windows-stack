@echo off
setlocal
title Voice Bot (Discord / VB-Cable / Soundpad), port 8089
rem Folder of this file (normally C:\AI\Tools\soundpad-tool)
set "TOOL_DIR=%~dp0"
if "%TOOL_DIR:~-1%"=="\" set "TOOL_DIR=%TOOL_DIR:~0,-1%"

rem Python: own .venv if present, otherwise the voice-server .venv (already has fastapi/uvicorn).
set "PY=%TOOL_DIR%\.venv\Scripts\python.exe"
if exist "%PY%" goto have_python
set "PY=%TOOL_DIR%\..\voice-server\.venv\Scripts\python.exe"
if exist "%PY%" goto have_python
echo [!] Python not found. Expected %TOOL_DIR%\.venv or %TOOL_DIR%\..\voice-server\.venv
pause
exit /b 1

:have_python
"%PY%" -c "import fastapi, uvicorn, httpx" >nul 2>nul
if errorlevel 1 (
    echo [!] fastapi, uvicorn or httpx is missing in %PY%
    echo     Run: "%PY%" -m pip install -r "%TOOL_DIR%\requirements.txt"
    pause
    exit /b 1
)

netstat -ano | findstr /r /c:":8089 .*LISTENING" >nul
if not errorlevel 1 (
    echo [*] Soundpad tool is already running on port 8089.
    exit /b 0
)

echo [*] Starting Soundpad TTS tool on port 8089 ...
echo     Open WebUI connects to http://host.docker.internal:8089  (API key: local or none)
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%PY%' -ArgumentList '%TOOL_DIR%\server.py' -WorkingDirectory '%TOOL_DIR%' -WindowStyle Hidden -RedirectStandardOutput '%TOOL_DIR%\server.out.log' -RedirectStandardError '%TOOL_DIR%\server.err.log'"
for /l %%i in (1,1,20) do (
  netstat -ano | findstr /r /c:":8089 .*LISTENING" >nul && goto ready
  timeout /t 1 /nobreak >nul
)
echo [!] Soundpad tool did not start. See %TOOL_DIR%\server.err.log
pause
exit /b 1

:ready
echo [*] Soundpad tool is running: http://127.0.0.1:8089/health
echo     Soundpad itself must be running for speech to be played.
endlocal
exit /b 0

@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Voice Bot (Discord / VB-Cable / Soundpad)
set "TOOL_DIR=%~dp0"
if "%TOOL_DIR:~-1%"=="\" set "TOOL_DIR=%TOOL_DIR:~0,-1%"
set "PY=%TOOL_DIR%\.venv\Scripts\python.exe"

netstat -ano | findstr /r /c:":8089 .*LISTENING" >nul
if errorlevel 1 (
    echo [*] Soundpad tool is not running. Starting it...
    call "%TOOL_DIR%\Start-Soundpad-Tool.bat"
    if errorlevel 1 (
        echo [!] Failed to start Soundpad tool.
        pause
        exit /b 1
    )
)

echo [*] Enabling hands-free listening and automatic replies...
"%PY%" -c "import httpx, json; r = httpx.Client(trust_env=False, timeout=60.0).post('http://127.0.0.1:8089/ears/start', json={'source':'both','auto_reply':True,'reply_mode':'always'}); r.raise_for_status(); d = r.json(); print('=== Hands-free voice bot ACTIVE ==='); print('Devices:', json.dumps(d.get('active_devices', {}), ensure_ascii=False)); print('reply_mode:', d.get('reply_mode'), 'auto_reply:', d.get('auto_reply')); print('Voice:', d.get('voice')); print('Optional hotkey:', d.get('hotkey'), '(registered:', d.get('hotkey_registered'), ')'); print('Config:', d.get('config_path'))"
if errorlevel 1 (
    echo [!] Failed to start ears on http://127.0.0.1:8089/ears/start
    pause
    exit /b 1
)

echo.
echo [*] Hands-free mode is ON. Just speak: no button and no trigger word are needed.
echo [*] The bot replies by itself to each heard phrase (VB-Cable, speakers or Soundpad, depending on output_mode).
echo [*] To stop listening: run Stop-Soundpad-Tool.bat or POST http://127.0.0.1:8089/ears/stop
echo.
pause
endlocal
exit /b 0

@echo off
title Stop Local AI
setlocal
rem Root folder = the folder where this file lives (normally C:\AI)
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo [*] Closing Goose Desktop...
taskkill /f /t /im Goose.exe >nul 2>nul

echo [*] Stopping Live Voice bridge (port 18765)...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":18765 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*goose-voice*live_bridge.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

rem Optional modules: stopping a port that is not listening does nothing, so skipped modules cause no errors.
echo [*] Stopping build tool server (8086), voice server (8087), KOMPAS-3D MCP (8088), voice bot (8089), PC voice control (8090), Colab MCP (8091) and ComfyUI (8188), if running...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8086 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8087 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8088 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8089 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8090 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8091 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8188 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul

echo [*] Stopping llama-swap and model engines...
taskkill /f /t /im llama-swap.exe >nul 2>nul
taskkill /f /t /im basalt.exe >nul 2>nul
taskkill /f /t /im llama-server.exe >nul 2>nul

echo [*] Stopped.
timeout /t 4 >nul
exit /b 0

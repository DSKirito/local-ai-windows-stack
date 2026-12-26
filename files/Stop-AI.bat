@echo off
title Stop Local AI
setlocal
rem Root folder = the folder where this file lives (normally C:\AI)
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem Optional modules: stopping a port that is not listening does nothing, so skipped modules cause no errors.
echo [*] Stopping build tool server (port 8086), voice server (port 8087), KOMPAS-3D MCP (port 8088), voice bot (port 8089), PC voice control (port 8090) and ComfyUI (port 8188), if running...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8086 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8087 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8088 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8089 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8090 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8188 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul

echo [*] Stopping llama-swap and model engines...
taskkill /f /t /im llama-swap.exe >nul 2>nul
taskkill /f /t /im basalt.exe >nul 2>nul
taskkill /f /t /im llama-server.exe >nul 2>nul

set "DOCKER=%ROOT%\Docker\resources\bin\docker.exe"
if not exist "%DOCKER%" set "DOCKER=docker"
set "PATH=%ROOT%\Docker\resources\bin;%PATH%"
echo [*] Stopping Open WebUI and SearXNG...
pushd "%ROOT%\Open-WebUI"
"%DOCKER%" compose down
popd
echo [*] Stopped. (Docker Desktop itself is left running.)
timeout /t 4 >nul
exit /b 0

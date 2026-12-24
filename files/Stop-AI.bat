@echo off
title Stop Local AI
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo [*] Stopping build tool server (port 8086)...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8086 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul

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

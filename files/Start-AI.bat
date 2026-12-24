@echo off
title Local AI
setlocal
rem Root folder = the folder where this file lives (normally C:\AI)
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%"

rem ---- Find Docker (installed into %ROOT%\Docker or the standard location) ----
set "DOCKER=%ROOT%\Docker\resources\bin\docker.exe"
if not exist "%DOCKER%" set "DOCKER=docker"
set "PATH=%ROOT%\Docker\resources\bin;%PATH%"
set "DOCKERDESKTOP=%ROOT%\Docker\Docker Desktop.exe"
if not exist "%DOCKERDESKTOP%" set "DOCKERDESKTOP=%ProgramFiles%\Docker\Docker\Docker Desktop.exe"

echo [*] Checking Docker...
"%DOCKER%" info >nul 2>nul
if not errorlevel 1 goto docker_ready
echo [*] Docker engine is not running. Starting Docker Desktop...
if exist "%DOCKERDESKTOP%" start "" "%DOCKERDESKTOP%"
for /l %%i in (1,1,90) do (
  "%DOCKER%" info >nul 2>nul && goto docker_ready
  timeout /t 2 /nobreak >nul
)
echo [!] Docker engine did not start. Open Docker Desktop manually and run Start-AI.bat again.
pause
exit /b 1

:docker_ready
echo [*] Starting Open WebUI and SearXNG...
pushd "%ROOT%\Open-WebUI"
"%DOCKER%" compose up -d
if errorlevel 1 echo [!] docker compose failed. See the messages above.
popd

echo [*] Scanning models and updating llama-swap config...
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\Router\sync-models.ps1"

rem ---- llama-swap (port 8085) ----
netstat -ano | findstr /r /c:":8085 .*LISTENING" >nul
if not errorlevel 1 (
  echo [*] llama-swap is already running on port 8085.
  goto swap_ready
)
if not exist "%ROOT%\Router\llama-swap.exe" (
  echo [!] llama-swap.exe not found in %ROOT%\Router. Run install.ps1 again.
  goto swap_ready
)
echo [*] Starting llama-swap on port 8085...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%ROOT%\Router\llama-swap.exe' -ArgumentList '--config','%ROOT%\Router\config.yaml','--listen','0.0.0.0:8085','--watch-config' -WorkingDirectory '%ROOT%\Router' -WindowStyle Minimized -RedirectStandardOutput '%ROOT%\Router\llama-swap.out.log' -RedirectStandardError '%ROOT%\Router\llama-swap.err.log'"
for /l %%i in (1,1,30) do (
  netstat -ano | findstr /r /c:":8085 .*LISTENING" >nul && goto swap_ready
  timeout /t 1 /nobreak >nul
)
echo [!] llama-swap did not start. See %ROOT%\Router\llama-swap.err.log

:swap_ready
rem ---- Build tool server for Open WebUI (port 8086) ----
netstat -ano | findstr /r /c:":8086 .*LISTENING" >nul
if not errorlevel 1 (
  echo [*] Build tool server is already running on port 8086.
  goto build_ready
)
if not exist "%ROOT%\Tools\build-mcp\.venv\Scripts\python.exe" (
  echo [!] Build tool server is not installed ^(%ROOT%\Tools\build-mcp\.venv^). Run install.ps1 again.
  goto build_ready
)
echo [*] Starting build tool server on port 8086...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%ROOT%\Tools\build-mcp\.venv\Scripts\python.exe' -ArgumentList '%ROOT%\Tools\build-mcp\server.py' -WorkingDirectory '%ROOT%\Tools\build-mcp' -WindowStyle Hidden -RedirectStandardOutput '%ROOT%\Tools\build-mcp\server.out.log' -RedirectStandardError '%ROOT%\Tools\build-mcp\server.err.log'"
for /l %%i in (1,1,20) do (
  netstat -ano | findstr /r /c:":8086 .*LISTENING" >nul && goto build_ready
  timeout /t 1 /nobreak >nul
)
echo [!] Build tool server did not start. See %ROOT%\Tools\build-mcp\server.err.log

:build_ready
echo [*] Waiting for Open WebUI...
for /l %%i in (1,1,60) do (
  curl.exe -s -o nul -f http://localhost:3000 && goto owui_ready
  timeout /t 2 /nobreak >nul
)
:owui_ready
echo.
echo [*] Open WebUI:  http://localhost:3000
echo [*] llama-swap:  http://localhost:8085/ui/
echo [*] Build tools: http://host.docker.internal:8086  (Open WebUI connector, API key: local or none)
echo [*] Connection for Open WebUI: http://host.docker.internal:8085/v1  (API key: local)
start "" "http://localhost:3000"
timeout /t 5 >nul
exit /b 0

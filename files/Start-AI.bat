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
rem ---- Optional: build tool server for Open WebUI (port 8086) ----
if not exist "%ROOT%\Tools\build-mcp\.venv\Scripts\python.exe" goto build_ready
if not exist "%ROOT%\Tools\build-mcp\server.py" goto build_ready
netstat -ano | findstr /r /c:":8086 .*LISTENING" >nul
if not errorlevel 1 (
  echo [*] Build tool server is already running on port 8086.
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
rem ---- Optional: local voice server for Open WebUI (port 8087) ----
if not exist "%ROOT%\Tools\voice-server\.venv\Scripts\python.exe" goto voice_ready
if not exist "%ROOT%\Tools\voice-server\server.py" goto voice_ready
netstat -ano | findstr /r /c:":8087 .*LISTENING" >nul
if not errorlevel 1 (
  echo [*] Voice server is already running on port 8087.
  goto voice_ready
)
echo [*] Starting voice server on port 8087...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%ROOT%\Tools\voice-server\.venv\Scripts\python.exe' -ArgumentList '%ROOT%\Tools\voice-server\server.py' -WorkingDirectory '%ROOT%\Tools\voice-server' -WindowStyle Hidden -RedirectStandardOutput '%ROOT%\Tools\voice-server\server.out.log' -RedirectStandardError '%ROOT%\Tools\voice-server\server.err.log'"
for /l %%i in (1,1,30) do (
  netstat -ano | findstr /r /c:":8087 .*LISTENING" >nul && goto voice_ready
  timeout /t 1 /nobreak >nul
)
echo [!] Voice server did not start. See %ROOT%\Tools\voice-server\server.err.log

:voice_ready
echo [*] Waiting for Open WebUI...
for /l %%i in (1,1,60) do (
  curl.exe -s -o nul -f http://localhost:3000 && goto owui_ready
  timeout /t 2 /nobreak >nul
)
:owui_ready
rem ---- Optional: hybrid Cloud + Local pipe (module 6) ----
if not exist "%ROOT%\Tools\hybrid-pipe\hybrid_cloud_local_pipe.py" goto hybrid_ready
if not exist "%ROOT%\Tools\hybrid-pipe\Register-HybridPipe.ps1" goto hybrid_ready
echo [*] Checking hybrid Cloud + Local pipe in Open WebUI...
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\Tools\hybrid-pipe\Register-HybridPipe.ps1" -Root "%ROOT%"
:hybrid_ready
rem ---- Optional: voice bot registration (module 7, "Voice Bot (Discord / VB-Cable / Soundpad)"): tool server + Pipe. The bot itself is started on demand with Start-Voice-Bot.bat ----
if not exist "%ROOT%\Tools\soundpad-tool\Register-SoundpadTool.ps1" goto soundpad_ready
echo [*] Checking voice bot (Discord / VB-Cable / Soundpad) in Open WebUI...
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\Tools\soundpad-tool\Register-SoundpadTool.ps1" -Root "%ROOT%" -RestartOpenWebUI
:soundpad_ready
echo.
echo [*] Open WebUI:  http://localhost:3000
echo [*] llama-swap:  http://localhost:8085/ui/
if exist "%ROOT%\Tools\build-mcp\.venv\Scripts\python.exe" echo [*] Build tools: http://host.docker.internal:8086  (Open WebUI connector, API key: local or none)
if exist "%ROOT%\Tools\voice-server\.venv\Scripts\python.exe" echo [*] Voice:       http://host.docker.internal:8087/v1  (Open WebUI Audio STT/TTS, API key: local)
if exist "%ROOT%\Tools\ComfyUI\.venv\Scripts\python.exe" echo [*] ComfyUI:     start separately with %ROOT%\Tools\ComfyUI\Start-ComfyUI.bat  (http://localhost:8188)
echo [*] Connection for Open WebUI: http://host.docker.internal:8085/v1  (API key: local)
start "" "http://localhost:3000"
timeout /t 5 >nul
exit /b 0

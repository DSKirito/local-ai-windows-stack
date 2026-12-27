@echo off
title Local AI (Goose Desktop)
setlocal
rem Root folder = the folder where this file lives (normally C:\AI)
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%"

rem Local addresses bypass the system proxy, if one is set.
set "NO_PROXY=127.0.0.1,localhost"
set "no_proxy=127.0.0.1,localhost"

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
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%ROOT%\Router\llama-swap.exe' -ArgumentList '--config','%ROOT%\Router\config.yaml','--listen','127.0.0.1:8085','--watch-config' -WorkingDirectory '%ROOT%\Router' -WindowStyle Minimized -RedirectStandardOutput '%ROOT%\Router\llama-swap.out.log' -RedirectStandardError '%ROOT%\Router\llama-swap.err.log'"
for /l %%i in (1,1,30) do (
  netstat -ano | findstr /r /c:":8085 .*LISTENING" >nul && goto swap_ready
  timeout /t 1 /nobreak >nul
)
echo [!] llama-swap did not start. See %ROOT%\Router\llama-swap.err.log

:swap_ready
rem ---- Optional: Google Colab MCP (Streamable HTTP, port 8091), connected in Goose as colab-mcp ----
if not exist "%ROOT%\Tools\colab-mcp\Start-Colab-MCP.bat" goto colab_ready
if not exist "%ROOT%\Tools\colab-mcp\.venv\Scripts\python.exe" goto colab_ready
netstat -ano | findstr /r /c:":8091 .*LISTENING" >nul
if not errorlevel 1 (
  echo [*] Colab MCP is already running on port 8091.
  goto colab_ready
)
echo [*] Starting Colab MCP on port 8091...
call "%ROOT%\Tools\colab-mcp\Start-Colab-MCP.bat" --background

:colab_ready
rem ---- Goose Desktop (starts the Live Voice bridge on 127.0.0.1:18765 itself) ----
set "GOOSE_EXE=%LOCALAPPDATA%\Programs\Goose\Goose.exe"
tasklist /fi "imagename eq Goose.exe" | findstr /i "Goose.exe" >nul
if not errorlevel 1 (
  echo [*] Goose Desktop is already running.
  goto goose_ready
)
if not exist "%GOOSE_EXE%" (
  echo [!] Goose Desktop not found: %GOOSE_EXE%
  goto goose_ready
)
echo [*] Starting Goose Desktop...
start "" "%GOOSE_EXE%"

:goose_ready
echo.
echo [*] llama-swap:    http://localhost:8085/ui/
echo [*] Voice bridge:  http://127.0.0.1:18765/health
if exist "%ROOT%\Tools\colab-mcp\.venv\Scripts\python.exe" echo [*] Colab MCP:     http://127.0.0.1:8091/mcp
if exist "%ROOT%\Tools\ComfyUI\.venv\Scripts\python.exe" echo [*] ComfyUI:       start separately with %ROOT%\Tools\ComfyUI\Start-ComfyUI.bat  (http://localhost:8188)
if exist "%ROOT%\Tools\kompas-mcp\Start-Kompas-MCP.bat" echo [*] KOMPAS-3D MCP: start separately with %ROOT%\Tools\kompas-mcp\Start-Kompas-MCP.bat
if exist "%ROOT%\Tools\soundpad-tool\Start-Voice-Bot.bat" echo [*] Voice bot:     start separately with %ROOT%\Tools\soundpad-tool\Start-Voice-Bot.bat
if exist "%ROOT%\Tools\pc-voice-control\Start-PC-Voice-Control.bat" echo [*] PC voice control: start separately with %ROOT%\Tools\pc-voice-control\Start-PC-Voice-Control.bat
timeout /t 5 >nul
exit /b 0

@echo off
setlocal
rem ComfyUI folder = the folder where this file lives (normally C:\AI\Tools\ComfyUI)
set "COMFY_DIR=%~dp0"
if "%COMFY_DIR:~-1%"=="\" set "COMFY_DIR=%COMFY_DIR:~0,-1%"
set "COMFY_PY=%COMFY_DIR%\.venv\Scripts\python.exe"
set "OUT_LOG=%COMFY_DIR%\comfyui.out.log"
set "ERR_LOG=%COMFY_DIR%\comfyui.err.log"
set "PID_FILE=%COMFY_DIR%\comfyui.pid"

if not exist "%COMFY_PY%" (
    echo [!] ComfyUI is not installed ^(%COMFY_PY% not found^). Run install.ps1 -WithComfyUI.
    pause
    exit /b 1
)

netstat -ano | findstr /r /c:":8188 .*LISTENING" >nul
if not errorlevel 1 (
    echo [*] ComfyUI is already running: http://localhost:8188
    if /i not "%~1"=="--no-browser" start "" "http://localhost:8188"
    exit /b 0
)

echo [*] Starting ComfyUI on http://localhost:8188 ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Start-Process -FilePath '%COMFY_PY%' -ArgumentList 'main.py','--listen','0.0.0.0','--port','8188' -WorkingDirectory '%COMFY_DIR%' -WindowStyle Hidden -RedirectStandardOutput '%OUT_LOG%' -RedirectStandardError '%ERR_LOG%' -PassThru; Set-Content -Path '%PID_FILE%' -Value $p.Id"
for /l %%i in (1,1,90) do (
  netstat -ano | findstr /r /c:":8188 .*LISTENING" >nul && goto ready
  timeout /t 1 /nobreak >nul
)
echo [!] ComfyUI did not start in 90 seconds. See %ERR_LOG%
exit /b 1

:ready
echo [*] ComfyUI is ready: http://localhost:8188   (stop: Stop-ComfyUI.bat)
if /i not "%~1"=="--no-browser" start "" "http://localhost:8188"
endlocal
exit /b 0

@echo off
setlocal
rem ComfyUI folder = the folder where this file lives (normally C:\AI\Tools\ComfyUI)
set "COMFY_DIR=%~dp0"
if "%COMFY_DIR:~-1%"=="\" set "COMFY_DIR=%COMFY_DIR:~0,-1%"
set "PID_FILE=%COMFY_DIR%\comfyui.pid"

echo [*] Stopping ComfyUI (port 8188)...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8188 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
if exist "%PID_FILE%" del /f /q "%PID_FILE%" >nul 2>nul
echo [*] ComfyUI stopped. Video memory (VRAM) used by it is released.
endlocal
exit /b 0

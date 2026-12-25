@echo off
setlocal
echo [*] Stopping Soundpad TTS tool (port 8089), if running...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8089 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
echo [*] Done.
endlocal
exit /b 0

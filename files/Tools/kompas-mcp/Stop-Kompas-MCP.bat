@echo off
setlocal
echo [*] Stopping KOMPAS-3D MCP bridge (port 8088), if running...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8088 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
echo [*] Done.
endlocal
exit /b 0

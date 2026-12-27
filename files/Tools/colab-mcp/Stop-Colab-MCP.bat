@echo off
setlocal
echo [*] Stopping Colab MCP (port 8091), if running...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8091 .*LISTENING"') do taskkill /f /t /pid %%p >nul 2>nul
echo [*] Done.
endlocal
exit /b 0

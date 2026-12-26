@echo off
chcp 65001 >nul
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /r /c:":8090 .*LISTENING"') do (
  taskkill /PID %%a /F >nul 2>&1
)
echo Модуль голосового управления ПК остановлен.

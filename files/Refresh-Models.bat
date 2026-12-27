@echo off
title Refresh models
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Router\sync-models.ps1"
echo.
echo If llama-swap is running, it reloads the new config automatically.
pause

@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo Xianyu Hunter Pro - Backend + Monitor Profile
echo ==========================================
echo Admin Center: http://127.0.0.1:8000/
echo Data Dir: %CD%\data
echo Monitor: backend will automatically open one READY Profile
echo.
echo Keep this window open while using the product.
echo.

XianyuHunterPro.exe

echo.
echo Backend stopped.
pause

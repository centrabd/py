@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY_EXE=C:\Program Files\Python312\python.exe"
if exist "%PY_EXE%" (
    "%PY_EXE%" "%~dp0app.py" --open-browser
) else (
    py -3 "%~dp0app.py" --open-browser
)

if errorlevel 1 (
    echo.
    echo [!] حدث خطأ أثناء التشغيل.
    pause
)

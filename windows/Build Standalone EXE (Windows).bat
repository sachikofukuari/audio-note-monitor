@echo off
setlocal
cd /d "%~dp0"
if exist "..\main.py" cd /d "%~dp0.."

echo Building standalone Audio Note Monitor V2.exe via PyInstaller...
powershell -NoProfile -ExecutionPolicy Bypass -File "windows\install_windows.ps1" -BuildExe
if errorlevel 1 (
    echo.
    echo Standalone EXE build encountered an issue. Review the messages above.
    pause
)

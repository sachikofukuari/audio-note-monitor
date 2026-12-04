@echo off
setlocal
cd /d "%~dp0"
if exist "..\main.py" cd /d "%~dp0.."

if exist "runtime\pythonw.exe" (
    start "" "runtime\pythonw.exe" "windows\AudioNoteMonitor.pyw" %*
    exit /b 0
)
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "windows\AudioNoteMonitor.pyw" %*
    exit /b 0
)
if exist "Audio Note Monitor.exe" (
    start "" "Audio Note Monitor.exe" %*
    exit /b 0
)

echo Bundled runtime\pythonw.exe was not found. Please extract the full Audio-Note-Monitor-Windows-Portable ZIP or run Setup.
pause
exit /b 1

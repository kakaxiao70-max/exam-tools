@echo off
cd /d "%~dp0"
chcp 65001 >nul

where python >nul 2>nul
if %errorlevel%==0 (
    python app.py %*
    if errorlevel 1 pause
    goto :eof
)

start msedge "%~dp0index.html" 2>nul || start chrome "%~dp0index.html" 2>nul || explorer "%~dp0index.html"

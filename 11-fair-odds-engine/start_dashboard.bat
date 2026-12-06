@echo off
pushd "%~dp0"
set "PY=D:\anaconda\python.exe"
if exist "D:\anaconda\Library\bin" set "PATH=D:\anaconda;D:\anaconda\Library\bin;D:\anaconda\Scripts;%PATH%"
if not exist "%PY%" set "PY=python"
echo ============================================================
echo Starting Football Fair-Odds Pricing Dashboard...
echo URL: http://localhost:8501
echo (Press Ctrl+C or close this window to stop the server)
echo ============================================================
"%PY%" -m streamlit run "%~dp0app.py" --browser.gatherUsageStats false
if errorlevel 1 pause
popd

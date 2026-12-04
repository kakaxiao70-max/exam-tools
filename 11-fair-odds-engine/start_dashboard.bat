@echo off
pushd "%~dp0"
set "PATH=D:\anaconda;D:\anaconda\Library\bin;D:\anaconda\Scripts;%PATH%"
echo ============================================================
echo Starting Football Fair-Odds Pricing Dashboard...
echo URL: http://localhost:8501
echo (Press Ctrl+C or close this window to stop the server)
echo ============================================================
"D:\anaconda\python.exe" -m streamlit run "%~dp0app.py" --browser.gatherUsageStats false
popd

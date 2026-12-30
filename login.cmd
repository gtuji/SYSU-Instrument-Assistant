@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
set "PYTHONUTF8=1"
if exist ".venv\Scripts\python.exe" goto check
goto setup
:check
".venv\Scripts\python.exe" -c "import playwright" >nul 2>&1
if not errorlevel 1 goto launch
:setup
call setup_browser.cmd
if errorlevel 1 goto fail
:launch
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -X utf8 main.py --school
) else (
    start "" ".venv\Scripts\python.exe" -X utf8 main.py --school
)
popd
exit /b 0
:fail
echo Operation stopped. Check the messages above.
pause
popd
exit /b 1

@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
set "PYTHONUTF8=1"
set "PYRUN=py -3"
py -3 -c "import sys, tkinter; assert sys.version_info >= (3,10)" >nul 2>&1
if not errorlevel 1 goto python_ok
set "PYRUN=python"
python -c "import sys, tkinter; assert sys.version_info >= (3,10)" >nul 2>&1
if not errorlevel 1 goto python_ok
echo Install Python 3.10+ from python.org, including Tcl/Tk and pip.
goto fail
:python_ok
if not exist ".venv\Scripts\python.exe" %PYRUN% -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -X utf8 browser_smoke.py
if errorlevel 1 goto fail
popd
exit /b 0
:fail
echo Operation stopped. Check the messages above.
pause
popd
exit /b 1

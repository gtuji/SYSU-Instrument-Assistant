@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
set "PYTHONUTF8=1"
set "PYRUN=py -3"
set "PYWEXE=pyw"
set "PYWRUN=pyw -3"
py -3 -c "import sys, tkinter; assert sys.version_info >= (3,10)" >nul 2>&1
if not errorlevel 1 goto python_ok
set "PYRUN=python"
set "PYWEXE=pythonw"
set "PYWRUN=pythonw"
python -c "import sys, tkinter; assert sys.version_info >= (3,10)" >nul 2>&1
if not errorlevel 1 goto python_ok
echo Install Python 3.10+ from python.org, including Tcl/Tk and pip.
goto fail
:python_ok
where %PYWEXE% >nul 2>&1
if not errorlevel 1 (
    start "" %PYWRUN% -X utf8 main.py
) else (
    start "" %PYRUN% -X utf8 main.py
)
popd
exit /b 0
:fail
echo Operation stopped. Check the messages above.
pause
popd
exit /b 1

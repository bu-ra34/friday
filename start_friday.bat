@echo off
cd /d "%~dp0"
pythonw -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw tray.py
    exit /b 0
)
pyw -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    start "" pyw -3 tray.py
    exit /b 0
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    python friday.py --pencere
    exit /b
)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    py -3 friday.py --pencere
    exit /b
)
echo HATA: Python 3.11+ bulunamadi. Lutfen https://www.python.org/downloads/ adresinden Python 3.12 kurun.
pause
exit /b 1

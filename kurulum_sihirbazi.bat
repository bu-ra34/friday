@echo off
cd /d "%~dp0"
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    python wizard.py
    goto :after_run
)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    py -3 wizard.py
    goto :after_run
)
echo HATA: Python 3.11+ bulunamadi. Lutfen https://www.python.org/downloads/ adresinden Python 3.12 kurun.
pause
exit /b 1
:after_run
set "RC=%errorlevel%"
if not "%RC%"=="0" pause
exit /b %RC%

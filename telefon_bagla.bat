@echo off
rem FRIDAY: telefonu bagla (Tailscale + QR). Cift tiklayin.
rem Teshis (hicbir seyi degistirmez): telefon_bagla.bat --kontrol
rem Tailscale baska bir Windows hesabina kilitliyse: telefon_bagla.bat --duzelt
cd /d "%~dp0"
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    python telefon.py %*
    goto :after_run
)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    py -3 telefon.py %*
    goto :after_run
)
echo HATA: Python 3.11+ bulunamadi. Lutfen once kurulum_sihirbazi.bat ile FRIDAY kurulumunu tamamlayin.
pause
exit /b 1
:after_run
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%

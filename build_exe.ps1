# FRIDAY baslaticisini dist\FRIDAY.exe olarak derler (PyInstaller). Model/bellek/gizli dosyalar pakete GIRMEZ.
# Baslatici sistem Python'unu calistirir (tray.py / friday.py); Python paketleri (WhatsApp aramalari icin soundcard,
# psutil, pywinauto dahil) EXE'ye gomulmez: requirements.txt + "aramalari kur" (callsetup.py, pip) ile kurulur.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
python -m pip show pyinstaller *> $null
if ($LASTEXITCODE -ne 0) { python -m pip install pyinstaller }
$icon = "packaging\friday.ico"
if (-not (Test-Path $icon) -and (Test-Path "mobile\pwa\icon-512.png")) {
    python -c "from PIL import Image; Image.open('mobile/pwa/icon-512.png').save('packaging/friday.ico', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])" 2>$null
}
$args = @("--noconfirm", "--clean", "--onefile", "--windowed", "--name", "FRIDAY",
          "--distpath", "dist", "--workpath", "build", "--specpath", "build", "--paths", (Resolve-Path ".").Path)
if (Test-Path $icon) { $args += @("--icon", (Resolve-Path $icon).Path) }
$args += (Resolve-Path "packaging\friday_launcher.py").Path
python -m PyInstaller @args
if ($LASTEXITCODE -ne 0) { throw "PyInstaller basarisiz" }
Get-Item dist\FRIDAY.exe | Format-List FullName, Length
Write-Host "Hazir: dist\FRIDAY.exe  (FRIDAY klasorune koyun ya da FRIDAY_HOME ayarlayin)"

# FRIDAY Android uygulamasini (packaging\android) derler -> dist\FRIDAY.apk
# Gerekenler: JDK 17+, Android SDK (ANDROID_HOME, platform 34 + build-tools), Gradle 8.7+ (veya gradlew).
# Kullanim: .\build_apk.ps1            (onerilen: telefon ilk acilista QR / baglanti koduyla eslesir)
#           .\build_apk.ps1 -Url https://pc.xxxx.ts.net/?t=...   (istege bagli: adresi APK'ya gomer)
#           .\build_apk.ps1 -UyandirmaYok   ("Hey Friday" modeli olmadan, ~40 MB daha kucuk)
# Telefondaki FRIDAY'in ustune kurulabilmesi icin AYNI bilgisayarda derleyin: debug imzasi (.android\debug.keystore) ayni olmali.
param([string]$Url = "", [switch]$UyandirmaYok)
$ErrorActionPreference = "Stop"
Set-Location "$PSScriptRoot\packaging\android"
$missing = @()
$javaVer = ""
try { $javaVer = (cmd /c "java -version 2>&1" | Select-Object -First 1).ToString() } catch { }
if ($javaVer -notmatch '"(1[7-9]|[2-9]\d)\.') { $missing += "JDK 17+ (bulunan: '$javaVer')" }
$sdk = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } else { $env:ANDROID_SDK_ROOT }
if (-not $sdk -or -not (Test-Path $sdk)) { $missing += "Android SDK (ANDROID_HOME)" }
$gradle = if (Test-Path ".\gradlew.bat") { ".\gradlew.bat" } elseif (Get-Command gradle -ErrorAction SilentlyContinue) { "gradle" } else { $null }
if (-not $gradle) { $missing += "Gradle 8.7+ (PATH'te 'gradle' ya da gradlew.bat)" }
if ($missing) {
    Write-Host "APK derlenemedi, eksikler:" -ForegroundColor Yellow
    $missing | ForEach-Object { Write-Host "  - $_" }
    Write-Host "Bkz. docs\KURULUM_PAKETLEME.md"
    exit 1
}
# "Hey Friday" modeli: Vosk kucuk Ingilizce model (Apache 2.0, ~40 MB), bir kez iner, depoya girmez
$model = "app\src\main\assets\model-en"
if ($UyandirmaYok) { if (Test-Path $model) { Remove-Item -Recurse -Force $model } }
elseif (-not (Test-Path "$model\am\final.mdl")) {
    $ad = "vosk-model-small-en-us-0.15"
    $gecici = Join-Path ([IO.Path]::GetTempPath()) "friday-$ad"
    Write-Host "Hey Friday modeli indiriliyor (alphacephei.com, ~40 MB)..."
    try {
        New-Item -ItemType Directory -Force $gecici | Out-Null
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = "SilentlyContinue"
        Invoke-WebRequest "https://alphacephei.com/vosk/models/$ad.zip" -OutFile "$gecici\m.zip" -UseBasicParsing
        Expand-Archive "$gecici\m.zip" $gecici -Force
        New-Item -ItemType Directory -Force (Split-Path $model) | Out-Null
        if (Test-Path $model) { Remove-Item -Recurse -Force $model }
        Move-Item "$gecici\$ad" $model
    } catch {
        Write-Host "Model inmedi ($($_.Exception.Message)). APK 'Hey Friday' olmadan derleniyor; sonra yeniden deneyin." -ForegroundColor Yellow
    }
}
"sdk.dir=$($sdk -replace '\\','/')" | Set-Content local.properties -Encoding ascii
$ErrorActionPreference = "Continue"  # Gradle uyarilarini stderr'e yazar; hata sayilmasin
$gargs = @("assembleDebug")
if ($Url) { $gargs += "-PfridayUrl=$Url" }
& $gradle @gargs
if ($LASTEXITCODE -ne 0) { throw "Gradle basarisiz" }
New-Item -ItemType Directory -Force "$PSScriptRoot\dist" | Out-Null
Copy-Item app\build\outputs\apk\debug\app-debug.apk "$PSScriptRoot\dist\FRIDAY.apk" -Force
$mb = [math]::Round((Get-Item "$PSScriptRoot\dist\FRIDAY.apk").Length / 1MB, 2)
Write-Host "Hazir: dist\FRIDAY.apk ($mb MB)"

<#
.SYNOPSIS
FRIDAY tek komut kurulum betiği (Windows PowerShell 5.1+).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File setup_friday.ps1
  powershell -ExecutionPolicy Bypass -File setup_friday.ps1 -Wizard
  powershell -ExecutionPolicy Bypass -File setup_friday.ps1 -WithDemoMcp -CreateShortcut
  powershell -ExecutionPolicy Bypass -File setup_friday.ps1 -WithDemoMcp -SkipPip
#>
param(
    [switch]$Wizard,
    [switch]$WithBrowser,
    [switch]$WithDemoMcp,
    [switch]$CreateShortcut,
    [switch]$SkipPip
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "=== FRIDAY Kurulum Sihirbazı ===" -ForegroundColor Cyan

function Resolve-FridayPython {
    $candidates = @()
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -and ($pyCmd.Source -notmatch '\\WindowsApps\\')) {
        $candidates += , @($pyCmd.Source)
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher -and $pyLauncher.Source -and ($pyLauncher.Source -notmatch '\\WindowsApps\\')) {
        $candidates += , @($pyLauncher.Source, "-3.12")
        $candidates += , @($pyLauncher.Source, "-3")
    }

    $bestInvalidVer = $null
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        foreach ($cand in $candidates) {
            $exe = $cand[0]
            $prefix = if ($cand.Count -gt 1) { $cand[1..($cand.Count - 1)] } else { @() }
            try {
                $out = & $exe @prefix -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}|{sys.executable}')" 2>$null
                if ($LASTEXITCODE -eq 0 -and $out) {
                    $parts = ($out | Select-Object -Last 1).ToString().Split('|', 2)
                    if ($parts.Count -eq 2) {
                        $verStr = $parts[0].Trim()
                        $exePath = $parts[1].Trim()
                        $verNums = $verStr.Split('.')
                        if ($verNums.Count -ge 2 -and (([int]$verNums[0] -gt 3) -or ([int]$verNums[0] -eq 3 -and [int]$verNums[1] -ge 11))) {
                            return @{ Version = $verStr; Executable = $exePath }
                        }
                        if (-not $bestInvalidVer) { $bestInvalidVer = $verStr }
                    }
                }
            } catch {
                # Bu adayı atla
            }
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }

    if ($bestInvalidVer) {
        return @{ Version = $bestInvalidVer; Executable = $null }
    }
    return $null
}

function Apply-DemoMcp {
    param([string]$StepLabel = "[3/4]")
    $mcpExample = Join-Path $PSScriptRoot "mcp_servers.example.json"
    $mcpTarget = Join-Path $PSScriptRoot "mcp_servers.json"
    if (Test-Path $mcpTarget) {
        Write-Host "$StepLabel mcp_servers.json zaten mevcut, üzerine yazılmadı." -ForegroundColor DarkGray
    } elseif (Test-Path $mcpExample) {
        Copy-Item -Path $mcpExample -Destination $mcpTarget
        Write-Host "$StepLabel Demo ERP MCP yapılandırması kopyalandı -> mcp_servers.json" -ForegroundColor Green
    } else {
        Write-Host "$StepLabel UYARI: mcp_servers.example.json bulunamadı." -ForegroundColor Yellow
    }
}

function Apply-DesktopShortcut {
    param([string]$StepLabel = "[4/4]")
    $desktop = [Environment]::GetFolderPath("Desktop")
    $lnkPath = Join-Path $desktop "FRIDAY.lnk"
    $ws = New-Object -ComObject WScript.Shell
    $sc = $ws.CreateShortcut($lnkPath)
    $sc.TargetPath = Join-Path $PSScriptRoot "start_friday.bat"
    $sc.WorkingDirectory = $PSScriptRoot
    $sc.Description = "FRIDAY Yerel Asistan ve Otomasyon Platformu"
    $sc.Save()
    Write-Host "$StepLabel Masaüstü kısayolu oluşturuldu: $lnkPath" -ForegroundColor Green
}

# 1. Python sürüm kontrolü (>= 3.11; WindowsApps mağaza kısayolunu reddet, py -3.12 / py -3 yedek)
$pyInfo = Resolve-FridayPython
if (-not $pyInfo) {
    Write-Host "HATA: Geçerli bir Python (3.11+) kurulumu bulunamadı (WindowsApps mağaza kısayolu yok sayıldı)." -ForegroundColor Red
    Write-Host "Lütfen https://www.python.org/downloads/ adresinden Python 3.12 indirip kurun ('Add python.exe to PATH' seçeneğini işaretleyin)." -ForegroundColor Yellow
    exit 1
}
if (-not $pyInfo.Executable) {
    Write-Host "HATA: Python 3.11+ gerekli (mevcut: $($pyInfo.Version))." -ForegroundColor Red
    Write-Host "Lütfen https://www.python.org/downloads/ adresinden Python 3.12 indirip kurun." -ForegroundColor Yellow
    exit 1
}
$pyExe = $pyInfo.Executable
$verCheck = $pyInfo.Version
Write-Host "[OK] Python $verCheck algılandı ($pyExe)." -ForegroundColor Green

if ($Wizard) {
    if ($WithDemoMcp) {
        Apply-DemoMcp -StepLabel "[Ön-Ayar]"
    }
    if ($CreateShortcut) {
        Apply-DesktopShortcut -StepLabel "[Ön-Ayar]"
    }
    Write-Host "Görsel Kurulum Sihirbazı başlatılıyor..." -ForegroundColor Cyan
    & $pyExe (Join-Path $PSScriptRoot "wizard.py")
    exit $LASTEXITCODE
}

# 2. Bağımlılıklar
if (-not $SkipPip) {
    Write-Host "[1/4] Python paketleri kuruluyor (requirements.txt)..." -ForegroundColor Yellow
    & $pyExe -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "HATA: pip kurulumu başarısız." -ForegroundColor Red
        exit $LASTEXITCODE
    }
} else {
    Write-Host "[1/4] pip kurulumu atlandı (-SkipPip)." -ForegroundColor DarkGray
}

# 3. Tarayıcı otomasyonu (isteğe bağlı)
if ($WithBrowser) {
    Write-Host "[2/4] Tarayıcı otomasyonu kuruluyor (setup_browser.ps1)..." -ForegroundColor Yellow
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "setup_browser.ps1") -Python $pyExe
    if ($LASTEXITCODE -ne 0) {
        Write-Host "HATA: setup_browser.ps1 başarısız." -ForegroundColor Red
        exit $LASTEXITCODE
    }
} else {
    Write-Host "[2/4] Tarayıcı kurulumu atlandı (isterseniz -WithBrowser ile ekleyin)." -ForegroundColor DarkGray
}

# 4. Demo ERP / Cari MCP yapılandırması (isteğe bağlı)
if ($WithDemoMcp) {
    Apply-DemoMcp -StepLabel "[3/4]"
} else {
    Write-Host "[3/4] Demo MCP kopyalanmadı (isterseniz -WithDemoMcp ile ekleyin)." -ForegroundColor DarkGray
}

# 5. Masaüstü kısayolu (isteğe bağlı)
if ($CreateShortcut) {
    Apply-DesktopShortcut -StepLabel "[4/4]"
} else {
    Write-Host "[4/4] Masaüstü kısayolu atlandı (-CreateShortcut ile eklenebilir)." -ForegroundColor DarkGray
}

Write-Host "`nSistem sağlığı kontrolü çalıştırılıyor..." -ForegroundColor Cyan
& $pyExe (Join-Path $PSScriptRoot "doctor.py")
$docCode = $LASTEXITCODE

Write-Host "`nBaşlatmak için:" -ForegroundColor Cyan
Write-Host "  - Grafik/Tepsi arayüzü : .\start_friday.bat"
Write-Host "  - Konsol (yazılı)      : python friday.py"
Write-Host "  - Konsol (sesli)       : python friday.py --ses"
Write-Host "  - Kurumsal rehber      : docs\KURUMSAL_OTOMASYON.md"

exit $docCode

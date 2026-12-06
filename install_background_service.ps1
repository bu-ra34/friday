# FRIDAY arka plan servisini kurar: bilgisayar açıldığında ve 5 dakikada bir, sahip oturum açmamış olsa da
# FRIDAY'i sizin hesabınızla (şifre saklamadan, S4U) sessiz çalıştırır. Yönetici izni gerekir (UAC).
# Kaldırmak: .\install_background_service.ps1 -Kaldir
param([switch]$Kaldir)
$ErrorActionPreference = "Stop"
$name = "FRIDAY Arka Plan"
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $args2 = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`"" + $(if ($Kaldir) { " -Kaldir" } else { "" })
    Start-Process powershell -Verb RunAs -ArgumentList $args2 -Wait
    exit
}
if ($Kaldir) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Kaldırıldı: $name"
    exit
}
$base = $PSScriptRoot
$user = $env:USERNAME
$pyw = (Get-Command pythonw -ErrorAction Stop).Source
# Servisin göremeyebileceği kullanıcı ortam değişkenleri
$envs = @{}
foreach ($n in @("FRIDAY_REMOTE_HOSTS", "FRIDAY_PWA_HOSTS")) {
    $v = [Environment]::GetEnvironmentVariable($n, "User"); if ($v) { $envs[$n] = $v }
}
$envs | ConvertTo-Json | Set-Content "$base\servis_env.json" -Encoding utf8

$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$base\friday_service.py`"" -WorkingDirectory $base
$boot = New-ScheduledTaskTrigger -AtStartup
$every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$user" -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName $name -Action $action -Trigger @($boot, $every) -Principal $principal `
    -Settings $settings -Description "FRIDAY: sahip oturumda değilken sessiz arka plan modu" -Force | Out-Null
Write-Host "Kuruldu: $name ($user, oturum açmadan; açılışta + 5 dk'da bir kontrol)"

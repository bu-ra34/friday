# FRIDAY context/KV benchmark. Starts a SEPARATE llama-server on port 8095 (never touches 8080), measures VRAM,
# prompt-processing and generation speed per (ctx, kv) combination, then stops only the process it started.
# The real FRIDAY brain fills the 8 GB GPU: run this after closing FRIDAY, or pass -NCpuMoe 40 for partial offload.
# Usage: powershell -ExecutionPolicy Bypass -File bench_ctx.ps1 [-Ctx 65536,131072] [-Kv q4_0,q8_0] [-NCpuMoe 30]
param([int[]]$Ctx = @(65536, 131072), [string[]]$Kv = @("q4_0"), [int]$NCpuMoe = 30, [int]$Port = 8095)
$ErrorActionPreference = "Stop"
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $base "llama\llama-server.exe"
$model = Join-Path $base "models\Qwen3.6-35B-A3B-Uncensored-IQ3_M.gguf"
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { throw "port $Port busy" }
$prompt = ("Bu bir hiz olcum metnidir. " * 700)  # ~6-7k token
$results = @()
foreach ($c in $Ctx) { foreach ($k in $Kv) {
    $vramBefore = [int](nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits)
    $log = Join-Path $env:TEMP "bench_ctx_${c}_${k}.log"
    $sargs = @("-m", $model, "--host", "127.0.0.1", "--port", "$Port", "--jinja", "-ngl", "99", "--n-cpu-moe", "$NCpuMoe",
              "-fa", "on", "-c", "$c", "-ctk", $k, "-ctv", $k, "-ub", "512", "-np", "2", "-kvu")
    $p = Start-Process -FilePath $exe -ArgumentList $sargs -PassThru -WindowStyle Hidden -RedirectStandardError $log
    try {
        $ok = $false
        for ($i = 0; $i -lt 180; $i++) {
            Start-Sleep 1
            if ($p.HasExited) { break }
            try { if ((Invoke-WebRequest "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) { $ok = $true; break } } catch {}
        }
        if (-not $ok) { $results += [pscustomobject]@{ctx=$c; kv=$k; status="failed to load (see $log)"}; continue }
        $vram = [int](nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits) - $vramBefore
        $body = @{prompt=$prompt; n_predict=128; cache_prompt=$false} | ConvertTo-Json
        $r = Invoke-RestMethod "http://127.0.0.1:$Port/completion" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 600
        $results += [pscustomobject]@{ctx=$c; kv=$k; status="ok"; vram_mib=$vram; prompt_tokens=$r.timings.prompt_n;
            pp_tok_s=[math]::Round($r.timings.prompt_per_second,1); tg_tok_s=[math]::Round($r.timings.predicted_per_second,1)}
    } finally {
        if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }  # only the process this script started
        Start-Sleep 3
    }
}}
$results | Format-Table -AutoSize
Write-Host "Apply: setx FRIDAY_CTX <ctx>; setx FRIDAY_KV <kv>  (then restart FRIDAY). Rollback: setx FRIDAY_CTX 65536; setx FRIDAY_KV q8_0"

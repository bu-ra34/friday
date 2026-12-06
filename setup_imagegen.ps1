# FRIDAY yerel görsel üretme kurulumu (imagegen.py). Kullanıcı kendisi çalıştırır:
#   powershell -ExecutionPolicy Bypass -File setup_imagegen.ps1            # varsayılan: stabilityai/sd-turbo
#   powershell -ExecutionPolicy Bypass -File setup_imagegen.ps1 -Model stabilityai/sdxl-turbo
#
# Kullanılan python: train\.venv (torch 2.10+cu128 zaten kurulu). Ana Python'a hiçbir şey kurulmaz.
# Paketler (train\.venv'de zaten var olabilir; varsa pip atlar): diffusers, transformers, accelerate, safetensors, pillow
# Modeller (sadece fp16 varyantı indirilir, HF önbelleği: %USERPROFILE%\.cache\huggingface\hub):
#   stabilityai/sd-turbo    ~2.6 GB  (SD 2.1 distil, 512-768 px, 1-4 adım)  <- önerilen, 8 GB paylaşılan VRAM için
#   stabilityai/sdxl-turbo  ~7 GB    (SDXL distil, 512-1024 px, daha kaliteli ama ~3-4 kat yavaş)
# sdxl-turbo seçilirse FRIDAY'i başlatmadan önce: $env:FRIDAY_IMAGEGEN_MODEL = "stabilityai/sdxl-turbo"
param([string]$Model = "stabilityai/sd-turbo")
$ErrorActionPreference = "Stop"
$py = Join-Path $PSScriptRoot "train\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Host "train\.venv bulunamadı: $py"; exit 1 }

Write-Host "1/2 Paketler (train\.venv) ..."
& $py -m pip install --upgrade "diffusers>=0.30" transformers accelerate safetensors pillow huggingface_hub
if ($LASTEXITCODE -ne 0) { exit 1 }

Write-Host "2/2 Model indiriliyor: $Model (fp16) ..."
$code = @"
from huggingface_hub import snapshot_download
p = snapshot_download('$Model', allow_patterns=['*.json', '*.txt', '*fp16.safetensors', 'tokenizer*/*'])
print('OK:', p)
"@
& $py -c $code
if ($LASTEXITCODE -ne 0) { exit 1 }

Write-Host "Test görseli (llama-server açıksa yavaş olabilir) ..."
$env:FRIDAY_IMAGEGEN_MODEL = $Model
python (Join-Path $PSScriptRoot "imagegen.py") "a red fox in snow, digital art"

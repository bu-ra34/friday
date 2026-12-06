# FRIDAY tarayıcı denetimi kurulumu: Playwright + Chromium (ayrı profil, gerçek tarayıcınıza dokunmaz)
param([string]$Python = "python")
$ErrorActionPreference = "Stop"

& $Python -m pip install --upgrade playwright
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m playwright install chromium
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# Download the handwriting model PaddleOCR-VL-1.5 during first-time setup.
# Uses exactly the same "llama-server -hf" command as start_llama.bat, so the files land in the
# same llama.cpp cache. When the model has loaded (/health = 200) it is ready: stop and exit 0.
# Exit 1 = not downloaded (network problem etc.); the one-click run will download it later.
# Keep this file ASCII only (Windows PowerShell 5.1 reads it with the system code page).
param([Parameter(Mandatory = $true)][string]$LS)

$repo = 'PaddlePaddle/PaddleOCR-VL-1.5-GGUF'
$port = 18080            # not 8080, so it never clashes with a running eform model service
$models = Join-Path $PSScriptRoot '..\models'

# Offline PCs: the two .gguf files are already in eform-hwr\models\ -> nothing to download
$gg = @(Get-ChildItem -Path $models -Filter *.gguf -ErrorAction SilentlyContinue)
if (($gg | Where-Object { $_.Name -match 'mmproj' }) -and ($gg | Where-Object { $_.Name -notmatch 'mmproj' })) {
    Write-Host "Local model files found in eform-hwr\models\ - no download needed."
    exit 0
}

Write-Host "Model: $repo"
$p = Start-Process -FilePath $LS -NoNewWindow -PassThru -ArgumentList @(
    '-hf', $repo, '--host', '127.0.0.1', '--port', "$port", '-c', '2048', '--device', 'none')
$deadline = (Get-Date).AddMinutes(90)
$ok = $false
try {
    while ((Get-Date) -lt $deadline) {
        if ($p.HasExited) { break }
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:$port/health" -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { $ok = $true; break }
        } catch { }          # not listening yet (still downloading) or 503 (still loading)
        Start-Sleep -Seconds 2
    }
} finally {
    if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
}
Write-Host ""
if ($ok) { Write-Host "Model downloaded and tested OK."; exit 0 }
exit 1

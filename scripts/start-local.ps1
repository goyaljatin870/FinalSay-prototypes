param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$backend = Join-Path $root 'backend'
$web = Join-Path $root 'apps\web'
$python = Join-Path $backend '.venv\Scripts\python.exe'
$vite = 'node_modules/vite/bin/vite.js'
$env:FINALSAY_ENVIRONMENT = 'development'
$env:FINALSAY_DATABASE_URL = 'sqlite:///./finalsay.db'
$env:FINALSAY_COMPARISON_MODEL = 'mock'
$env:FINALSAY_ANCHOR = 'local'
$env:FINALSAY_OFFLINE = 'true'
$env:FINALSAY_ALLOW_OFFLINE_SOURCE_POLLING = 'true'
$env:FINALSAY_ENABLE_BACKGROUND_SCHEDULER = 'true'
$env:FINALSAY_SCRAPE_INTERVAL_SECONDS = '3600'
$env:HF_HUB_OFFLINE = '1'
$env:VITE_API_URL = '/api'
$env:VITE_BASE_URL = '/'
$env:FINALSAY_API_PROXY_TARGET = 'http://127.0.0.1:8000'
if (Test-Path 'C:\Program Files\Tesseract-OCR\tesseract.exe') {
    $env:FINALSAY_TESSERACT_CMD = 'C:\Program Files\Tesseract-OCR\tesseract.exe'
}
if (!(Test-Path $python) -or !(Test-Path (Join-Path $web $vite))) {
    throw 'Local dependencies are missing. Set up backend/.venv and apps/web/node_modules before starting offline.'
}
$node = (Get-Command node.exe).Source
$ports = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port
if (8000 -in $ports -or 5173 -in $ports) { throw 'FinalSay needs free local ports 8000 and 5173.' }

$services = @()
try {
    $services += Start-Process $python -ArgumentList '-m uvicorn finalsay.main:app --host 127.0.0.1 --port 8000' -WorkingDirectory $backend -NoNewWindow -PassThru
    $services += Start-Process $node -ArgumentList "$vite --host 127.0.0.1 --port 5173 --strictPort" -WorkingDirectory $web -NoNewWindow -PassThru
    $url = 'http://127.0.0.1:5173'
    $deadline = (Get-Date).AddSeconds(90)
    do {
        if ($services.Where({ $_.HasExited })) { throw 'A FinalSay service exited during startup.' }
        try {
            $ready = (Invoke-RestMethod "$url/api/health/ready" -TimeoutSec 2).status -eq 'ok'
        } catch { $ready = $false }
        if (!$ready) { Start-Sleep -Milliseconds 500 }
    } until ($ready -or (Get-Date) -gt $deadline)
    if (!$ready) { throw 'Timed out waiting for the local API and database.' }
    Write-Host "FinalSay is running at $url. Press Ctrl+C here to stop both services."
    if (!$NoBrowser) { Start-Process $url }
    while (!$services.Where({ $_.HasExited })) { Start-Sleep -Seconds 1 }
    throw 'A FinalSay service exited.'
} finally {
    foreach ($service in $services) {
        if (!$service.HasExited) { taskkill.exe /PID $service.Id /T /F | Out-Null }
    }
}

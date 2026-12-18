param([switch]$NoBrowser)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$bindAddress = "127.0.0.1"
$port = 8768
$url = "http://${bindAddress}:$port"

$schema = $null
try {
    $schema = Invoke-RestMethod "$url/openapi.json" -TimeoutSec 3
} catch {
    # A stopped server has no OpenAPI endpoint yet.
}
if ($schema.paths.'/api/storyboard/preview') {
    Write-Host "Singularity Studio is already running at $url" -ForegroundColor Cyan
    if (-not $NoBrowser) { Start-Process $url }
    return
}

Write-Host "Starting Singularity Studio on $url ..." -ForegroundColor Cyan
$opener = $null
if (-not $NoBrowser) {
    $opener = Start-Job -ArgumentList $url -ScriptBlock {
        param($studioUrl)
        for ($i = 0; $i -lt 30; $i++) {
            try {
                $schema = Invoke-RestMethod "$studioUrl/openapi.json" -TimeoutSec 2 -ErrorAction Stop
                if ($schema.paths.'/api/storyboard/preview') {
                    Start-Process $studioUrl
                    return
                }
            } catch { }
            Start-Sleep -Milliseconds 300
        }
    }
}
try {
    $pythonExe = if (Test-Path -LiteralPath '.\.venv\Scripts\python.exe') { '.\.venv\Scripts\python.exe' } else { 'python' }
    & $pythonExe -m uvicorn app:app --host $bindAddress --port $port --no-access-log --no-proxy-headers
    if ($LASTEXITCODE -ne 0) { throw "Studio could not start on $url. Check the server error above." }
} finally {
    if ($opener) { Remove-Job -Job $opener -Force }
}

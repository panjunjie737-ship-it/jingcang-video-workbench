$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$config = Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot 'settings.json') | ConvertFrom-Json
if ($config.host -ne '127.0.0.1') { throw 'Local pilot only. Configure and verify HTTPS before enabling LAN.' }
$translationStarter = $env:MATERIAL_LOCAL_TRANSLATION_STARTER
if ($translationStarter -and (Test-Path -LiteralPath $translationStarter -PathType Leaf)) {
  & $translationStarter
}
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$runtimeData = Join-Path $PSScriptRoot 'data'
New-Item -ItemType Directory -Path $runtimeData -Force | Out-Null
$workerRunning = Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $pythonPath -and $_.CommandLine -match 'workbench.worker' }
if (-not $workerRunning) {
  Start-Process -FilePath $pythonPath -ArgumentList '-m workbench.worker' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeData 'worker.out.log') -RedirectStandardError (Join-Path $runtimeData 'worker.err.log') | Out-Null
}
$url = 'http://127.0.0.1:' + $config.port
$running = $false
try { $running = (Invoke-WebRequest -UseBasicParsing -Uri ($url + '/api/bootstrap') -TimeoutSec 2).StatusCode -eq 200 } catch {}
if (-not $running) {
  $serverArgs = '-m uvicorn workbench.api:app --host 127.0.0.1 --port ' + $config.port
  Start-Process -FilePath $pythonPath -ArgumentList $serverArgs -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeData 'server.out.log') -RedirectStandardError (Join-Path $runtimeData 'server.err.log') | Out-Null
}
$ready = $false
for ($attempt = 0; $attempt -lt 20; $attempt++) {
  try {
    $health = Invoke-RestMethod -Uri ($url + '/api/bootstrap') -TimeoutSec 2
    if ($health.PSObject.Properties.Name -contains 'setup_required') { $ready = $true; break }
  } catch {}
  Start-Sleep -Milliseconds 300
}
if (-not $ready) { throw 'Workbench failed to start. Check data/server.err.log and the configured port.' }
Write-Host ('Workbench ready: ' + $url)
if ($config.local_no_auth) {
  Write-Host 'Local mode: no account or password required. Do not expose this server to the network.'
} else {
  Write-Host 'First visit: create your administrator account. No default password.'
}

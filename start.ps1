param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$config = Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot 'settings.json') | ConvertFrom-Json
if ($env:MATERIAL_HOST) { $config.host = $env:MATERIAL_HOST }
if ($env:MATERIAL_PORT) { $config.port = [int]$env:MATERIAL_PORT }
if ($null -ne $env:MATERIAL_LOCAL_NO_AUTH -and $env:MATERIAL_LOCAL_NO_AUTH -ne '') {
  $config.local_no_auth = $env:MATERIAL_LOCAL_NO_AUTH.Trim().ToLowerInvariant() -in @('1', 'true', 'yes', 'on')
}
if ($null -ne $env:MATERIAL_TRUSTED_LAN_NO_AUTH -and $env:MATERIAL_TRUSTED_LAN_NO_AUTH -ne '') {
  $config.trusted_lan_no_auth = $env:MATERIAL_TRUSTED_LAN_NO_AUTH.Trim().ToLowerInvariant() -in @('1', 'true', 'yes', 'on')
}
if ($null -eq $config.trusted_lan_no_auth) { $config | Add-Member -NotePropertyName trusted_lan_no_auth -NotePropertyValue $false }
if ($config.local_no_auth -and $config.trusted_lan_no_auth) {
  throw 'Local and trusted-LAN passwordless modes cannot both be enabled.'
}
if ($config.host -ne '127.0.0.1' -and $config.local_no_auth) {
  throw 'Network binding is blocked while local_no_auth is enabled.'
}
$translationStarter = $env:MATERIAL_LOCAL_TRANSLATION_STARTER
if ($translationStarter -and (Test-Path -LiteralPath $translationStarter -PathType Leaf)) {
  & $translationStarter
}
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$runtimeData = Join-Path $PSScriptRoot 'data'
New-Item -ItemType Directory -Path $runtimeData -Force | Out-Null
if ($config.host -ne '127.0.0.1' -and -not $config.local_no_auth -and -not $config.trusted_lan_no_auth) {
  $adminCount = & $pythonPath -c "from workbench import db; db.init(); print(len(db.rows('SELECT id FROM users WHERE role=? AND active=1',('admin',))))"
  if ($LASTEXITCODE -ne 0 -or [int]$adminCount -lt 1) {
    throw 'Authenticated server mode requires an administrator account. Run the local administrator setup first.'
  }
}
$workerRunning = Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $pythonPath -and $_.CommandLine -match 'workbench.worker' }
if (-not $workerRunning) {
  Start-Process -FilePath $pythonPath -ArgumentList '-m workbench.worker' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeData 'worker.out.log') -RedirectStandardError (Join-Path $runtimeData 'worker.err.log') | Out-Null
}
$url = 'http://127.0.0.1:' + $config.port
$running = $false
try { $running = (Invoke-WebRequest -UseBasicParsing -Uri ($url + '/api/bootstrap') -TimeoutSec 2).StatusCode -eq 200 } catch {}
if (-not $running) {
  $serverArgs = '-m uvicorn workbench.api:app --host ' + $config.host + ' --port ' + $config.port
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
} elseif ($config.trusted_lan_no_auth) {
  Write-Host 'Trusted LAN mode: select the employee identity once per browser, then no password is required.'
} else {
  Write-Host 'Authenticated mode: sign in with an administrator or team account.'
}

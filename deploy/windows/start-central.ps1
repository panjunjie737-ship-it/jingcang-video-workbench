[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$LanAddress,
  [int]$Port = 8767,
  [string]$AllowedHosts = ''
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
if (-not $AllowedHosts) {
  $AllowedHosts = @($LanAddress, '127.0.0.1', 'localhost', [System.Net.Dns]::GetHostName()) -join ','
}

$env:MATERIAL_HOST = '0.0.0.0'
$env:MATERIAL_PORT = [string]$Port
$env:MATERIAL_LOCAL_NO_AUTH = '0'
$env:MATERIAL_TRUSTED_LAN_NO_AUTH = '1'
$env:AI_API_CALL_POLICY = 'off'
$env:MATERIAL_COPY_AI_POLICY = 'allowed'
$env:MATERIAL_SECURE_COOKIE = '0'
$env:MATERIAL_ALLOWED_HOSTS = $AllowedHosts

$pythonPath = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
  throw 'The workbench Python environment is missing.'
}
Set-Location -LiteralPath $RepositoryRoot
$runtimeData = Join-Path $RepositoryRoot 'data'
New-Item -ItemType Directory -Path $runtimeData -Force | Out-Null
$workerRunning = Get-CimInstance Win32_Process | Where-Object {
  $_.ExecutablePath -eq $pythonPath -and $_.CommandLine -match 'workbench.worker'
}
if (-not $workerRunning) {
  Start-Process -FilePath $pythonPath -ArgumentList '-m workbench.worker' -WorkingDirectory $RepositoryRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeData 'worker.out.log') -RedirectStandardError (Join-Path $runtimeData 'worker.err.log') | Out-Null
}

$existing = $null
try {
  $existing = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $Port + '/api/bootstrap') -TimeoutSec 3
} catch {
  # No healthy listener: start the configured server below.
}
if ($existing) {
  if ($existing.access_mode -eq 'trusted_lan_device') {
    Write-Host ('Workbench already running with employee device binding on port ' + $Port)
    return
  }
  if ($existing.local_no_auth) {
    throw 'The running workbench is in no-login mode; stop it safely before starting the login-protected server.'
  }
  Write-Host ('Workbench already running with login protection on port ' + $Port)
  return
}

$status = [ordered]@{
  mode = 'central_lan_device_binding'
  access_url = 'http://' + $LanAddress + ':' + $Port + '/'
  allowed_hosts = $AllowedHosts -split ','
  started = (Get-Date).ToUniversalTime().ToString('o')
  supervisor_pid = $PID
}
$status | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $RepositoryRoot 'data\central-server-status.json') -Encoding UTF8
Write-Host ('Team access: ' + $status.access_url)
Write-Host 'Each browser selects its employee identity once, then enters without a password.'
Write-Host 'This address is for the trusted local network only.'

& $pythonPath -m uvicorn workbench.api:app --host 0.0.0.0 --port $Port
if ($LASTEXITCODE -ne 0) { throw 'The central workbench server stopped unexpectedly.' }

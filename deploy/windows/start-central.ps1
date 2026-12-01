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
$env:MATERIAL_SECURE_COOKIE = '0'
$env:MATERIAL_ALLOWED_HOSTS = $AllowedHosts

$pythonPath = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
  throw 'The workbench Python environment is missing.'
}
Set-Location -LiteralPath $RepositoryRoot
$adminCount = & $pythonPath -c "from workbench import db; db.init(); print(len(db.rows('SELECT id FROM users WHERE role=? AND active=1',('admin',))))"
if ($LASTEXITCODE -ne 0 -or [int]$adminCount -lt 1) {
  throw 'Authenticated server mode requires an administrator account.'
}

$runtimeData = Join-Path $RepositoryRoot 'data'
New-Item -ItemType Directory -Path $runtimeData -Force | Out-Null
$workerRunning = Get-CimInstance Win32_Process | Where-Object {
  $_.ExecutablePath -eq $pythonPath -and $_.CommandLine -match 'workbench.worker'
}
if (-not $workerRunning) {
  Start-Process -FilePath $pythonPath -ArgumentList '-m workbench.worker' -WorkingDirectory $RepositoryRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeData 'worker.out.log') -RedirectStandardError (Join-Path $runtimeData 'worker.err.log') | Out-Null
}

$status = [ordered]@{
  mode = 'central_lan'
  access_url = 'http://' + $LanAddress + ':' + $Port + '/'
  allowed_hosts = $AllowedHosts -split ','
  started = (Get-Date).ToUniversalTime().ToString('o')
  supervisor_pid = $PID
}
$status | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $RepositoryRoot 'data\central-server-status.json') -Encoding UTF8
Write-Host ('Team access: ' + $status.access_url)
Write-Host 'This first-stage address is for the trusted local network only.'

& $pythonPath -m uvicorn workbench.api:app --host 0.0.0.0 --port $Port
if ($LASTEXITCODE -ne 0) { throw 'The central workbench server stopped unexpectedly.' }

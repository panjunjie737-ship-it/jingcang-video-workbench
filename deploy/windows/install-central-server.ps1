[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$LanAddress,
  [int]$Port = 8767,
  [string]$TaskName = 'Jingcang Central Server',
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$launcher = Join-Path $RepositoryRoot 'deploy\windows\start-central.ps1'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw 'The central server launcher is missing.' }
if ($Port -lt 1024 -or $Port -gt 65535) { throw 'Port must be between 1024 and 65535.' }

if (-not $LanAddress) {
  $LanAddress = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
    Where-Object {
      $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' -and
      $_.AddressState -eq 'Preferred'
    } |
    Select-Object -First 1 -ExpandProperty IPAddress
}
if ($LanAddress -notmatch '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)') {
  throw 'Phase one only permits a private LAN IPv4 address.'
}

$hostName = [System.Net.Dns]::GetHostName()
$allowedHosts = @($LanAddress, '127.0.0.1', 'localhost', $hostName) -join ','
$arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $launcher + '" -RepositoryRoot "' + $RepositoryRoot + '" -LanAddress "' + $LanAddress + '" -Port ' + $Port + ' -AllowedHosts "' + $allowedHosts + '"'
$plan = [ordered]@{
  task_name = $TaskName
  repository_root = $RepositoryRoot
  python = $Python
  listen_address = '0.0.0.0'
  access_url = 'http://' + $LanAddress + ':' + $Port + '/'
  allowed_hosts = $allowedHosts -split ','
  local_no_auth = $false
  secure_cookie = $false
  requires_existing_admin = $true
  command = 'powershell.exe ' + $arguments
}
if ($DryRun) { $plan | ConvertTo-Json -Compress; exit 0 }

$dataPath = Join-Path $RepositoryRoot 'data'
$databasePath = Join-Path $dataPath 'catalog.sqlite3'
if (-not (Test-Path -LiteralPath $databasePath -PathType Leaf)) {
  throw 'The workbench database is missing. Start the local workbench before enabling team access.'
}
$adminCount = & $Python -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('select count(*) from users where role=? and active=1',('admin',)).fetchone()[0])" $databasePath
if ($LASTEXITCODE -ne 0 -or [int]$adminCount -lt 1) {
  throw 'No administrator exists. Create the first administrator from http://127.0.0.1:8767 before enabling team access.'
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments -WorkingDirectory $RepositoryRoot
$logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$watchdogTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$task = New-ScheduledTask -Action $action -Trigger @($logonTrigger, $watchdogTrigger) -Principal $principal -Settings $settings -Description 'Start the authenticated Jingcang central workbench for trusted LAN users.'

Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
$ready = $false
$probeUrl = 'http://' + $LanAddress + ':' + $Port + '/api/bootstrap'
for ($attempt = 0; $attempt -lt 120; $attempt++) {
  try {
    $response = Invoke-WebRequest -UseBasicParsing -Uri $probeUrl -TimeoutSec 2
    if ($response.StatusCode -eq 200) { $ready = $true; break }
  } catch {}
  Start-Sleep -Milliseconds 500
}
if (-not $ready) {
  Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  throw 'Central server startup failed; the automatic startup task was rolled back.'
}

$plan | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $dataPath 'central-server-plan.json') -Encoding UTF8
Write-Host ('Installed scheduled task: ' + $TaskName)
Write-Host ('Team access: ' + $plan.access_url)
Write-Host ('If another computer cannot connect, allow inbound TCP ' + $Port + ' for Private networks in Windows Firewall.')

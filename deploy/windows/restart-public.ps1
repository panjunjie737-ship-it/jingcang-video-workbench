[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$TaskName = 'Jingcang Public Entry',
  [int]$Port = 8768
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$previous = Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$processes = Get-CimInstance Win32_Process | Where-Object {
  $_.ExecutablePath -eq $Python -and
  $_.CommandLine -match 'uvicorn\s+workbench\.api:app' -and
  $_.CommandLine -match ('--port\s+' + $Port + '(\s|$)') -and
  $_.CommandLine -match '--lifespan\s+off'
}
foreach ($process in $processes) { Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue }
Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
$ready = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
  try {
    $probe = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $Port + '/api/bootstrap') -TimeoutSec 2
    $listener = Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess
    if ($listener -and $listener -ne $previous -and -not $probe.local_no_auth -and -not $probe.setup_required) {
      $ready = $true
      break
    }
  } catch {}
  Start-Sleep -Milliseconds 500
}
if (-not $ready) { throw 'The authenticated public entry did not restart with a new process.' }
Write-Host ('Public workbench entry restarted on local port ' + $Port)

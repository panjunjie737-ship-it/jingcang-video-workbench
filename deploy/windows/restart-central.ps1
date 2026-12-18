[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$TaskName = 'Jingcang Central Server'
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$planPath = Join-Path $RepositoryRoot 'data\central-server-plan.json'
$runtimeStatusPath = Join-Path $RepositoryRoot 'data\server-status.json'
if (-not (Test-Path -LiteralPath $planPath -PathType Leaf)) {
  throw 'Central server plan is missing; reinstall the central server task before restarting it.'
}
$plan = Get-Content -Raw -Encoding UTF8 $planPath | ConvertFrom-Json
if ($plan.task_name -and $plan.task_name -ne $TaskName) {
  throw ('Central server task mismatch: expected ' + $plan.task_name + ', received ' + $TaskName)
}
$probeUrl = ([string]$plan.access_url).TrimEnd('/') + '/api/bootstrap'
if (-not $probeUrl.StartsWith('http://')) {
  throw 'Central server plan contains an invalid access URL.'
}
$previousPid = 0
if (Test-Path -LiteralPath $runtimeStatusPath -PathType Leaf) {
  try { $previousPid = [int](Get-Content -Raw -Encoding UTF8 $runtimeStatusPath | ConvertFrom-Json).pid } catch {}
}

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$processes = Get-CimInstance Win32_Process | Where-Object {
  $_.ExecutablePath -eq $Python -and
  ($_.CommandLine -match 'workbench\.worker' -or $_.CommandLine -match 'uvicorn\s+workbench\.api:app')
}
foreach ($process in $processes) {
  Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
}

Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
$ready = $false
for ($attempt = 0; $attempt -lt 120; $attempt++) {
  try {
    $response = Invoke-RestMethod -Uri $probeUrl -TimeoutSec 2
    $runtime = Get-Content -Raw -Encoding UTF8 $runtimeStatusPath | ConvertFrom-Json
    if ($response.access_mode -eq 'trusted_lan_device' -and [int]$runtime.pid -gt 0 -and [int]$runtime.pid -ne $previousPid) {
      $ready = $true
      break
    }
  } catch {}
  Start-Sleep -Milliseconds 500
}
if (-not $ready) {
  throw 'Central workbench did not return in trusted-LAN employee-binding mode with a new server process.'
}
Write-Host ('Central workbench restarted and verified: ' + $probeUrl)

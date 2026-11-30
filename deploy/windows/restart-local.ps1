[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path

$processes = Get-CimInstance Win32_Process | Where-Object {
  $_.ExecutablePath -eq $Python -and
  ($_.CommandLine -match 'workbench\.worker' -or $_.CommandLine -match 'uvicorn\s+workbench\.api:app')
}
foreach ($process in $processes) {
  Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop
}

& (Join-Path $RepositoryRoot 'start.ps1')

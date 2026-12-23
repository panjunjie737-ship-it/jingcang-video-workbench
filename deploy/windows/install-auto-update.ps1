[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$Git = '',
  [string]$TaskName = 'Jingcang Auto Update',
  [string]$CentralTaskName = 'Jingcang Central Server',
  [ValidateRange(5, 1440)][int]$IntervalMinutes = 15,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
if ($Git) {
  $Git = (Resolve-Path -LiteralPath $Git).Path
}
else {
  $Git = (Get-Command git.exe -ErrorAction Stop).Source
}
$updateScript = Join-Path $RepositoryRoot 'deploy\windows\pull-and-verify.ps1'
if (-not (Test-Path -LiteralPath $updateScript -PathType Leaf)) {
  throw 'The Jingcang updater script is missing.'
}
if (-not (Test-Path -LiteralPath (Join-Path $RepositoryRoot '.git'))) {
  throw 'RepositoryRoot is not a Git checkout. Clone the repository instead of using a source ZIP when enabling automatic updates.'
}

$arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $updateScript + '" -RepositoryRoot "' + $RepositoryRoot + '" -Python "' + $Python + '" -Git "' + $Git + '" -CentralTaskName "' + $CentralTaskName + '" -RestartLocal'
$plan = [ordered]@{
  task_name = $TaskName
  repository_root = $RepositoryRoot
  python = $Python
  git = $Git
  principal = 'S4U'
  interval_minutes = $IntervalMinutes
  triggers = @('startup', 'every-15-minutes')
  command = 'powershell.exe ' + $arguments
}
if ($DryRun) {
  $plan | ConvertTo-Json -Compress
  exit 0
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments -WorkingDirectory $RepositoryRoot
$triggers = @(
  New-ScheduledTaskTrigger -AtStartup
  New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
)
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$task = New-ScheduledTask -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Description 'Pull only verified Jingcang main updates, validate them locally, and restart the central workbench with automatic rollback.'
Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null

Write-Host "Installed scheduled task: $TaskName"
Write-Host ("The task checks at startup and every $IntervalMinutes minutes without waiting for an interactive login or idle state.")
Write-Host ('Update status: ' + (Join-Path $RepositoryRoot 'data\update-status.json'))

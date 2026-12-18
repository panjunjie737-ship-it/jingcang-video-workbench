[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$TaskName = 'Jingcang Auto Update',
  [string]$CentralTaskName = 'Jingcang Central Server',
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$updateScript = Join-Path $RepositoryRoot 'deploy\windows\pull-and-verify.ps1'
if (-not (Test-Path -LiteralPath $updateScript -PathType Leaf)) {
  throw 'The Jingcang updater script is missing.'
}
if (-not (Test-Path -LiteralPath (Join-Path $RepositoryRoot '.git'))) {
  throw 'RepositoryRoot is not a Git checkout. Clone the repository instead of using a source ZIP when enabling automatic updates.'
}

$arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $updateScript + '" -RepositoryRoot "' + $RepositoryRoot + '" -Python "' + $Python + '" -CentralTaskName "' + $CentralTaskName + '" -RestartLocal'
$plan = [ordered]@{
  task_name = $TaskName
  repository_root = $RepositoryRoot
  python = $Python
  triggers = @('logon', 'daily-04:00')
  command = 'powershell.exe ' + $arguments
}
if ($DryRun) {
  $plan | ConvertTo-Json -Compress
  exit 0
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments -WorkingDirectory $RepositoryRoot
$triggers = @(
  New-ScheduledTaskTrigger -AtLogOn -User $identity
  New-ScheduledTaskTrigger -Daily -At '04:00'
)
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfIdle -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
$task = New-ScheduledTask -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Description 'Pull only verified Jingcang main updates, validate them locally, and restart the local workbench.'
Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null

Write-Host "Installed scheduled task: $TaskName"
Write-Host 'The task checks at Windows logon and daily at 04:00 when the computer is idle.'
Write-Host ('Update status: ' + (Join-Path $RepositoryRoot 'data\update-status.json'))

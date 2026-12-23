[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [Parameter(Mandatory = $true)][string]$Git,
  [string]$ServiceName = '',
  [string]$CentralTaskName = '',
  [switch]$RestartLocal,
  [string]$GitHubRepository = 'panjunjie737-ship-it/jingcang-video-workbench'
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$Git = (Resolve-Path -LiteralPath $Git).Path
$statusPath = Join-Path $RepositoryRoot 'data\update-status.json'
$validationRoot = $null
$current = ''
$target = ''
$activated = $false

function Write-UpdateStatus {
  param([string]$Status, [string]$Message)
  $directory = Split-Path -Parent $statusPath
  New-Item -ItemType Directory -Path $directory -Force | Out-Null
  $temporary = $statusPath + '.tmp'
  [ordered]@{
    status = $Status
    message = $Message
    current = $current
    target = $target
    checked_at = [DateTimeOffset]::Now.ToString('o')
  } | ConvertTo-Json | Set-Content -LiteralPath $temporary -Encoding UTF8
  Move-Item -LiteralPath $temporary -Destination $statusPath -Force
}

function Restart-ActiveWorkbench {
  if ($ServiceName) {
    Restart-Service -Name $ServiceName -ErrorAction Stop
  }
  elseif ($CentralTaskName -and (Test-Path -LiteralPath (Join-Path $RepositoryRoot 'data\central-server-plan.json'))) {
    & (Join-Path $RepositoryRoot 'deploy\windows\restart-central.ps1') -RepositoryRoot $RepositoryRoot -Python $Python -TaskName $CentralTaskName
    if ($LASTEXITCODE -ne 0) { throw 'Central workbench restart failed.' }
  }
  elseif ($RestartLocal) {
    & (Join-Path $RepositoryRoot 'deploy\windows\restart-local.ps1') -RepositoryRoot $RepositoryRoot -Python $Python
    if ($LASTEXITCODE -ne 0) { throw 'Local workbench restart failed.' }
  }
  $publicPlanPath = Join-Path $RepositoryRoot 'data\public-entry-plan.json'
  if (Test-Path -LiteralPath $publicPlanPath -PathType Leaf) {
    $publicPlan = Get-Content -Raw -Encoding UTF8 $publicPlanPath | ConvertFrom-Json
    & (Join-Path $RepositoryRoot 'deploy\windows\restart-public.ps1') -RepositoryRoot $RepositoryRoot -Python $Python -TaskName $publicPlan.task_name -Port ([int]$publicPlan.port)
    if ($LASTEXITCODE -ne 0) { throw 'Public workbench restart failed.' }
  }
}

try {
  Write-UpdateStatus -Status 'checking' -Message 'Checking origin/main for a verified update.'
  Set-Location -LiteralPath $RepositoryRoot
  if (-not (Test-Path -LiteralPath '.git' -PathType Container)) {
    throw 'RepositoryRoot is not a Git checkout.'
  }
  $dirty = & $Git status --porcelain
  if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the production checkout.' }
  if ($dirty) {
    throw 'Production checkout has local changes; refusing to overwrite them.'
  }

  & $Git fetch --prune origin main
  if ($LASTEXITCODE -ne 0) { throw 'Could not fetch origin/main.' }
  $current = (& $Git rev-parse HEAD).Trim()
  $target = (& $Git rev-parse origin/main).Trim()
  if ($current -eq $target) {
    Write-UpdateStatus -Status 'current' -Message 'The local workbench already matches origin/main.'
    Write-Host "Already current: $current"
    exit 0
  }

  & $Git merge-base --is-ancestor $current $target
  if ($LASTEXITCODE -ne 0) {
    throw 'Production update is not a fast-forward.'
  }

  $headers = @{
    Accept = 'application/vnd.github+json'
    'User-Agent' = 'Jingcang-Windows-Updater'
  }
  $runsUri = "https://api.github.com/repos/$GitHubRepository/actions/runs?head_sha=$target&branch=main&per_page=20"
  $runs = Invoke-RestMethod -UseBasicParsing -Headers $headers -Uri $runsUri -TimeoutSec 30
  $verifiedRun = $runs.workflow_runs |
    Where-Object { $_.name -eq 'public-ci' -and $_.head_sha -eq $target } |
    Sort-Object -Property created_at -Descending |
    Select-Object -First 1
  if (-not $verifiedRun -or $verifiedRun.status -ne 'completed' -or $verifiedRun.conclusion -ne 'success') {
    throw "origin/main $target has not passed the public-ci workflow yet. The next scheduled check will retry."
  }

  $validationRoot = Join-Path ([IO.Path]::GetTempPath()) ("jingcang-verify-" + $target.Substring(0, 12))
  if (Test-Path -LiteralPath $validationRoot) {
    & $Git worktree remove --force $validationRoot 2>$null
    if (Test-Path -LiteralPath $validationRoot) {
      Remove-Item -LiteralPath $validationRoot -Recurse -Force
    }
  }
  & $Git worktree add --detach $validationRoot $target
  if ($LASTEXITCODE -ne 0) { throw 'Could not create the isolated update validation checkout.' }

  Copy-Item -LiteralPath (Join-Path $validationRoot 'settings.example.json') -Destination (Join-Path $validationRoot 'settings.json')
  $requirementsChanged = $false
  & $Git diff --quiet $current $target -- requirements.txt requirements-dev.txt
  if ($LASTEXITCODE -eq 1) { $requirementsChanged = $true }
  elseif ($LASTEXITCODE -ne 0) { throw 'Could not compare dependency manifests.' }
  if ($requirementsChanged) {
    & $Python -m pip install -r (Join-Path $validationRoot 'requirements.txt') -r (Join-Path $validationRoot 'requirements-dev.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed; the current version remains active.' }
  }

  $previousEngine = $env:MATERIAL_ENGINE
  try {
    $env:MATERIAL_ENGINE = $validationRoot
    Push-Location -LiteralPath $validationRoot
    & $Python scripts\public_repo_audit.py
    if ($LASTEXITCODE -ne 0) { throw 'Public repository audit failed before activation.' }
    & $Python -m pytest -q tests\test_public_deployment.py tests\test_framework_intake_failures.py
    if ($LASTEXITCODE -ne 0) { throw 'Local deployment tests failed before activation.' }
  }
  finally {
    Pop-Location
    $env:MATERIAL_ENGINE = $previousEngine
  }

  Set-Location -LiteralPath $RepositoryRoot
  & $Git worktree remove --force $validationRoot
  if ($LASTEXITCODE -ne 0) { throw 'Could not remove the update validation checkout.' }
  $validationRoot = $null

  & $Git merge --ff-only $target
  if ($LASTEXITCODE -ne 0) { throw 'Could not activate the verified update.' }
  $activated = $true

  Restart-ActiveWorkbench
  Write-UpdateStatus -Status 'updated' -Message 'Verified origin/main, activated the update, and passed the service health check.'
  Write-Host "Activated $target"
}
catch {
  $failureMessage = $_.Exception.Message
  if ($validationRoot -and (Test-Path -LiteralPath $validationRoot)) {
    Set-Location -LiteralPath $RepositoryRoot
    & $Git worktree remove --force $validationRoot 2>$null
  }
  if ($activated -and $current) {
    try {
      Set-Location -LiteralPath $RepositoryRoot
      & $Git reset --hard $current
      if ($LASTEXITCODE -ne 0) { throw "Could not reset the production checkout to $current." }
      Restart-ActiveWorkbench
      $failureMessage += " Rollback restored $current and restarted the previous version."
    }
    catch {
      $failureMessage += " Rollback failed: $($_.Exception.Message)"
    }
  }
  Write-UpdateStatus -Status 'failed' -Message $failureMessage
  throw $failureMessage
}

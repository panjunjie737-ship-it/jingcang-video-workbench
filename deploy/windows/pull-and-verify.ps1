param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$ServiceName = ''
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $RepositoryRoot

if (-not (Test-Path -LiteralPath '.git' -PathType Container)) {
  throw 'RepositoryRoot is not a Git checkout.'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
  throw 'Configured Python executable does not exist.'
}
if (git status --porcelain) {
  throw 'Production checkout has local changes; refusing to overwrite them.'
}

git fetch --prune origin main
$current = (git rev-parse HEAD).Trim()
$target = (git rev-parse origin/main).Trim()
if ($current -eq $target) {
  Write-Host "Already current: $current"
  exit 0
}

git merge-base --is-ancestor $current $target
if ($LASTEXITCODE -ne 0) {
  throw 'Production update is not a fast-forward.'
}

git merge --ff-only $target
& $Python scripts\public_repo_audit.py
if ($LASTEXITCODE -ne 0) { throw 'Public repository audit failed after update.' }
& $Python -m pytest -q tests\test_public_deployment.py tests\test_workbench.py tests\test_framework_intake_failures.py
if ($LASTEXITCODE -ne 0) { throw 'Core deployment tests failed after update.' }

if ($ServiceName) {
  Restart-Service -Name $ServiceName -ErrorAction Stop
}
Write-Host "Activated $target"

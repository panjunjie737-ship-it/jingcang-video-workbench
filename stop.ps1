$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$activeJobs = & $pythonPath -m scripts.active_jobs
if ($LASTEXITCODE -ne 0) { throw 'Unable to inspect running tasks. Stop aborted.' }
if ([int]$activeJobs -gt 0) { throw 'Tasks are running. Cancel them in the workbench and wait for completion before stopping.' }
foreach ($entry in @(@{File='server-status.json';Pattern='workbench.api:app'},@{File='worker-status.json';Pattern='workbench.worker'})) {
  $statusPath = Join-Path (Join-Path $PSScriptRoot 'data') $entry.File
  if (Test-Path -LiteralPath $statusPath) {
    $state = Get-Content -Raw -Encoding UTF8 $statusPath | ConvertFrom-Json
    $processId = [int]$state.pid
    $process = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $processId)
    if ($process -and $process.Name -eq 'python.exe' -and $process.CommandLine -match [regex]::Escape($entry.Pattern)) {
      Stop-Process -Id $processId
      Write-Host ('Stopped ' + $entry.Pattern)
    }
  }
}
$translationStopper = 'F:\视频素材\5.17-cjj-0-副本013516\models\qwen3-4b\stop-local-translation.ps1'
if (Test-Path -LiteralPath $translationStopper -PathType Leaf) {
  & $translationStopper
}

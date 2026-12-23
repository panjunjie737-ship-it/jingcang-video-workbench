[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$PublicHost,
  [int]$Port = 8768
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$PublicHost = $PublicHost.Trim().TrimEnd('.').ToLowerInvariant()
if ($PublicHost -notmatch '^[a-z0-9][a-z0-9.-]*\.ts\.net$') { throw 'Expected a Tailscale HTTPS hostname.' }
if ($Port -lt 1024 -or $Port -gt 65535) { throw 'Port must be between 1024 and 65535.' }
$pythonPath = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'The workbench Python environment is missing.' }
if (-not (Test-Path -LiteralPath (Join-Path $RepositoryRoot 'data\catalog.sqlite3') -PathType Leaf)) { throw 'The shared workbench database is missing.' }

$env:MATERIAL_HOST = '127.0.0.1'
$env:MATERIAL_PORT = [string]$Port
$env:MATERIAL_LOCAL_NO_AUTH = '0'
$env:MATERIAL_TRUSTED_LAN_NO_AUTH = '0'
$env:MATERIAL_SECURE_COOKIE = '1'
$env:MATERIAL_ALLOWED_HOSTS = @($PublicHost, '127.0.0.1', 'localhost') -join ','
$env:AI_API_CALL_POLICY = 'off'
$env:MATERIAL_COPY_AI_POLICY = 'allowed'
Set-Location -LiteralPath $RepositoryRoot

# The LAN server owns startup recovery and the worker. This HTTP entry shares
# its data but must not run a second set of recovery hooks.
& $pythonPath -m uvicorn workbench.api:app --host 127.0.0.1 --port $Port --lifespan off --no-access-log
if ($LASTEXITCODE -ne 0) { throw 'The public workbench entry stopped unexpectedly.' }

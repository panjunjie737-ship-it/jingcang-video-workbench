[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$RepositoryRoot,
  [Parameter(Mandatory = $true)][string]$LanAddress,
  [int]$Port = 8767,
  [string]$AllowedHosts = ''
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path -LiteralPath $RepositoryRoot).Path
if (-not $AllowedHosts) {
  $AllowedHosts = @($LanAddress, '127.0.0.1', 'localhost', [System.Net.Dns]::GetHostName()) -join ','
}

$env:MATERIAL_HOST = '0.0.0.0'
$env:MATERIAL_PORT = [string]$Port
$env:MATERIAL_LOCAL_NO_AUTH = '0'
$env:MATERIAL_SECURE_COOKIE = '0'
$env:MATERIAL_ALLOWED_HOSTS = $AllowedHosts

& (Join-Path $RepositoryRoot 'start.ps1') -NoBrowser
if ($LASTEXITCODE -ne 0) { throw 'The central workbench failed to start.' }

$status = [ordered]@{
  mode = 'central_lan'
  access_url = 'http://' + $LanAddress + ':' + $Port + '/'
  allowed_hosts = $AllowedHosts -split ','
  started = (Get-Date).ToUniversalTime().ToString('o')
}
$status | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $RepositoryRoot 'data\central-server-status.json') -Encoding UTF8
Write-Host ('Team access: ' + $status.access_url)
Write-Host 'This first-stage address is for the trusted local network only.'

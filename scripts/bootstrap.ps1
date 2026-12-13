# Create .env and random secrets. Safe to re-run: existing files are never overwritten.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { Copy-Item (Join-Path $root '.env.example') $envFile }
$secrets = Join-Path $root 'secrets'
foreach ($dir in $secrets, "$secrets\db", "$secrets\tls", (Join-Path $root 'backups')) {
  New-Item -ItemType Directory -Force $dir | Out-Null
}
# Only the current user, administrators and SYSTEM may read the secrets.
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls $secrets /inheritance:r /grant:r "*${me}:(OI)(CI)F" '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'could not restrict permissions on secrets' }

$rng = [Security.Cryptography.RandomNumberGenerator]::Create()
foreach ($name in 'management_password','app_db_password','grafana_db_password','exporter_db_password',
                  'grafana_admin_password','grafana_secret_key','webhook_token','discovery_token') {
  $file = Join-Path $secrets $name
  if (-not (Test-Path $file)) {
    $bytes = New-Object byte[] 32
    $rng.GetBytes($bytes)
    [IO.File]::WriteAllText($file, -join ($bytes | ForEach-Object { $_.ToString('x2') }))
    Write-Host "created secrets/$name"
  }
}
foreach ($name in 'smtp_password','telegram_bot_token') {
  $file = Join-Path $secrets $name
  if (-not (Test-Path $file)) { [IO.File]::WriteAllText($file, 'unset') }
}
Write-Host 'Review .env, then: docker compose up -d --build'
Write-Host 'Grafana admin password: secrets/grafana_admin_password'

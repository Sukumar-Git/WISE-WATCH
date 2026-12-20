# Used by docker-start.bat. The password is never printed: it is in the .env file.
param([string]$Action = "start")
Set-Location (Split-Path $PSScriptRoot -Parent)

function Stop-WithMessage($text) { Write-Host "`n  $text`n"; exit 1 }

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Stop-WithMessage "Docker is not installed. Get Docker Desktop from https://www.docker.com/products/docker-desktop/ and try again."
}
docker info *> $null
if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Docker is not running. Open Docker Desktop, wait until it says it is running, and try again." }
if ($Action -eq "stop") { docker compose down; exit $LASTEXITCODE }

# ---- .env: made from the example, with a random password in place of an empty or built-in one
$file = Join-Path (Get-Location) ".env"
if (-not (Test-Path $file)) { Copy-Item ".env.example" $file; Write-Host "  Made the .env file." }
$text = [IO.File]::ReadAllText($file)
$hasHash = $text -match '(?m)^WISEWATCH_PASSWORD_HASH=[^\s]+'
$m = [regex]::Match($text, '(?m)^WISEWATCH_PASSWORD=([^\r\n]*)')
if (-not $hasHash -and (-not $m.Success -or $m.Groups[1].Value.Trim() -in @("", "wisewatch"))) {
  $bytes = New-Object byte[] 12
  $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($bytes); $rng.Dispose()
  $line = "WISEWATCH_PASSWORD=" + (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
  if ($m.Success) { $text = $text.Remove($m.Index, $m.Length).Insert($m.Index, $line) }
  else { $text = $text.TrimEnd() + "`r`n" + $line + "`r`n" }
  [IO.File]::WriteAllText($file, $text, (New-Object Text.UTF8Encoding($false)))
  Write-Host "  Put a new random admin password in .env (the line WISEWATCH_PASSWORD)."
}

# ---- port: the one WiseWatch already has, else your own setting, else the first free one from 8000
$port = $env:WISEWATCH_PORT
if (-not $port) { $p = [regex]::Match($text, '(?m)^WISEWATCH_PORT=(\d+)'); if ($p.Success) { $port = $p.Groups[1].Value } }
if (-not $port) {
  $now = (docker ps --filter "label=com.docker.compose.project.working_dir=$(Get-Location)" --format "{{.Ports}}") -join ""
  if ($now -match ':(\d+)->8000') { $port = $Matches[1] }
}
if (-not $port) {
  $busy = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | ForEach-Object { $_.Port }
  $port = 8000..8050 | Where-Object { $_ -notin $busy } | Select-Object -First 1
}
$env:WISEWATCH_PORT = "$port"

Write-Host "  Building and starting WiseWatch. The first time takes several minutes."
docker compose up --build -d
if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Docker could not start WiseWatch. The lines above say why." }

$url = "http://127.0.0.1:$port"
for ($i = 0; $i -lt 90; $i++) {
  try { $null = Invoke-WebRequest "$url/healthz" -UseBasicParsing -TimeoutSec 3; $up = $true; break } catch { Start-Sleep 2 }
}
if (-not $up) { docker compose logs --tail 20; Stop-WithMessage "WiseWatch did not answer in 3 minutes. The lines above may say why." }
Write-Host "`n  WiseWatch is running: $url"
Write-Host "  Your username and password are in the .env file. Stop it with:  docker-start.bat stop`n"
if (-not $env:WISEWATCH_NO_BROWSER) { Start-Process $url }

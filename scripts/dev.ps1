# Runs every Python service natively (infra comes from `docker compose up -d postgres redis clickhouse`).
# Usage: powershell -File scripts/dev.ps1 [-Mock]
param([switch]$Mock)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:PYTHONIOENCODING = "utf-8"
if (Test-Path "$root\deploy\certs\ca-bundle.pem") {
  # behind a TLS-intercepting proxy: trust the exported corporate CA bundle
  $env:SSL_CERT_FILE = "$root\deploy\certs\ca-bundle.pem"; $env:REQUESTS_CA_BUNDLE = $env:SSL_CERT_FILE
}
if ($Mock) { $env:MOCK_PROVIDER_ENABLED = "true" }
$py = "$root\.venv\Scripts\python.exe"
$procs = @(
  @{ n = "gateway";       a = @("-m", "uvicorn", "tomato.gateway.main:app", "--port", "8000", "--no-access-log") },
  @{ n = "control-plane"; a = @("-m", "uvicorn", "tomato.control.main:app", "--port", "8001", "--no-access-log") },
  @{ n = "trace-worker";  a = @("-m", "tomato.workers.trace_worker") },
  @{ n = "jobs-worker";   a = @("-m", "tomato.workers.jobs_worker") },
  @{ n = "refund-agent";  a = @("-m", "uvicorn", "tomato.agent.main:app", "--port", "8002", "--no-access-log") }
)
New-Item -ItemType Directory -Force "$root\.logs" | Out-Null
$ids = @()
foreach ($p in $procs) {
  $proc = Start-Process -FilePath $py -ArgumentList $p.a -RedirectStandardOutput "$root\.logs\$($p.n).out.log" `
    -RedirectStandardError "$root\.logs\$($p.n).log" -PassThru -WindowStyle Hidden
  $ids += $proc.Id
  "{0,-14} pid {1}" -f $p.n, $proc.Id
}
$ids | Set-Content "$root\.logs\pids"
"Logs in .logs\  - stop with: Get-Content .logs\pids | ForEach-Object { Stop-Process -Id `$_ }"

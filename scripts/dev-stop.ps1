# Stops the services started by scripts/dev.ps1 (each venv launcher plus its python child).
$root = Split-Path -Parent $PSScriptRoot
$pids = Get-Content "$root\.logs\pids" -ErrorAction SilentlyContinue
foreach ($p in $pids) {
  Get-CimInstance Win32_Process -Filter "ParentProcessId=$p" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Stop-Process -Id $p -Force -ErrorAction SilentlyContinue
}
"stopped: $($pids -join ', ')"

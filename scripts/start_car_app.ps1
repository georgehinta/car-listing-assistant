# Starts the car posting web app (127.0.0.1:8765) in the background, if it is not already running.
# Output goes to logs/car_app.log (git-ignored). Used by the "AI-HQ Car App" logon task.
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$port = 8765

# Tailscale Serve listens on the same port number on the tailnet address; only a local listener counts.
if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -in "127.0.0.1", "0.0.0.0", "::1", "::" }) {
    Write-Output "Car app already listening on port $port."
    exit 0
}

$python = (Get-Command python).Source
New-Item -ItemType Directory -Force (Join-Path $repo "logs") | Out-Null
$log = Join-Path $repo "logs\car_app.log"
$err = Join-Path $repo "logs\car_app.err.log"

Start-Process -FilePath $python -ArgumentList "-m", "agents.automotive_sales.app.server" `
    -WorkingDirectory $repo -WindowStyle Hidden `
    -RedirectStandardOutput $log -RedirectStandardError $err
Write-Output "Car app starting on http://127.0.0.1:$port (log: $log)."

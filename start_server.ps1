# Starts the remote expense tracker server. Used by the Windows scheduled task.
# No secrets are stored here. The settings (GitHub login, signing key, allowed
# users) are read from the Windows user environment variables.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Keep the log outside the project folder so it never goes to GitHub.
$logDir = Join-Path $env:LOCALAPPDATA "ExpenseTracker"
New-Item -ItemType Directory -Force $logDir | Out-Null

uv run expense_tracker_remote.py *> (Join-Path $logDir "server.log")

# One-command local launcher for FastAPI backend + React Vite dashboard
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = "$RepoRoot;$RepoRoot\code"

Write-Host "Starting FastAPI backend at http://127.0.0.1:8000 ..."
$backend = Start-Process -FilePath "python" -ArgumentList "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", "8000" -WorkingDirectory $RepoRoot -PassThru

Write-Host "Starting Vite frontend at http://127.0.0.1:5173 ..."
$frontend = Start-Process -FilePath "npm.cmd" -ArgumentList "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173" -WorkingDirectory "$RepoRoot\frontend" -PassThru

Write-Host ""
Write-Host "Dashboard URL : http://127.0.0.1:5173/"
Write-Host "API Docs URL  : http://127.0.0.1:8000/docs"
Write-Host "Press Ctrl+C or stop PIDs $($backend.Id), $($frontend.Id) when finished."

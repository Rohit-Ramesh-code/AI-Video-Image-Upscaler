# Pull the latest XRAI Enhance code and refresh the virtual environment.
# Safe to run again. Does not delete videos, models, or the .venv.
#Requires -Version 5.1
$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location -LiteralPath $RepoRoot

function Fail([string]$Message) {
    Write-Host ""
    Write-Host $Message
    exit 1
}

Write-Host "Updating XRAI Enhance"
Write-Host $RepoRoot
Write-Host ""

$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    Fail @"
Git was not found.

  winget install --id Git.Git -e

Open a new PowerShell after installing, then run update.ps1 again.
"@
}

if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot ".git"))) {
    Fail @"
This folder is not a git clone, so there is nothing to pull.
Clone the project, then run install.ps1 from that folder.
"@
}

$venvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Fail @"
No virtual environment yet. Install first:

  powershell -ExecutionPolicy Bypass -File .\install.ps1
"@
}

Write-Host "Pulling the latest commit from GitHub..."
& git pull --ff-only
if ($LASTEXITCODE -ne 0) {
    Fail "git pull did not finish. If you edited files here, commit or move those edits aside, then run update.ps1 again."
}

Write-Host ""
Write-Host "Downloading large FFmpeg files from Git LFS..."
& git lfs pull
if ($LASTEXITCODE -ne 0) {
    Write-Host "git lfs pull did not finish. The ONNX models are normal git files and are already in models\onnx."
    Write-Host "ffmpeg.exe, ffprobe.exe, and ffplay.exe need Git LFS. Install it, then run update.ps1 again:"
    Write-Host "  git lfs install"
    Write-Host "Or put FFmpeg on PATH with: winget install --id Gyan.FFmpeg -e"
}

Write-Host ""
Write-Host "Refreshing Python packages..."
& $venvPython -m pip install --disable-pip-version-check -r (Join-Path $RepoRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Fail "pip install failed. The code was pulled, but the packages are not up to date."
}

Write-Host ""
Write-Host "XRAI Enhance is up to date. Close this window and open the app from the XRAI Enhance shortcut."

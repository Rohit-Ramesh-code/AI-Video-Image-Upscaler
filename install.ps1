# Install XRAI Enhance for the current Windows user.
# Safe to run again. Does not delete an existing .venv or any video files.
#Requires -Version 5.1
$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location -LiteralPath $RepoRoot

$AppName = "XRAI Enhance"
$UpdateName = "Update XRAI Enhance"

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message"
}

function Fail([string]$Message) {
    Write-Host ""
    Write-Host $Message
    exit 1
}

function Get-ShortcutSet {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $programs = [Environment]::GetFolderPath("Programs")
    $menu = Join-Path $programs $AppName
    return [pscustomobject]@{
        Desktop = Join-Path $desktop "$AppName.lnk"
        MenuDir = $menu
        Launch  = Join-Path $menu "$AppName.lnk"
        Update  = Join-Path $menu "$UpdateName.lnk"
    }
}

function Find-Python314 {
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        $out = & py -3.14 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            return @($out)[-1].ToString().Trim()
        }
    }
    foreach ($name in @("python")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($cmd.Source -like "*\WindowsApps\*") { continue }
        $out = & $cmd.Source -c "import sys; print(sys.executable if sys.version_info[:2] == (3, 14) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $text = @($out)[-1].ToString().Trim()
            if ($text) { return $text }
        }
    }
    return $null
}

function Test-LfsPointer([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $item = Get-Item -LiteralPath $Path
    if ($item.Length -gt 1024) { return $false }
    $head = Get-Content -LiteralPath $Path -TotalCount 1 -ErrorAction SilentlyContinue
    return ($head -like "version https://git-lfs.github.com/spec/*")
}

function Find-FfmpegPair {
    $script:SawLfsPointer = $false
    $ffmpeg = $env:XRAIENHANCE_FFMPEG
    if ($ffmpeg -and (Test-Path -LiteralPath $ffmpeg)) {
        $dir = Split-Path -Parent $ffmpeg
        $probe = $env:XRAIENHANCE_FFPROBE
        if (-not $probe) { $probe = Join-Path $dir "ffprobe.exe" }
        if ((Test-Path -LiteralPath $probe) -and -not (Test-LfsPointer $ffmpeg) -and -not (Test-LfsPointer $probe)) {
            return $ffmpeg
        }
        if ((Test-LfsPointer $ffmpeg) -or (Test-LfsPointer $probe)) {
            $script:SawLfsPointer = $true
        }
    }

    $tools = Join-Path $RepoRoot "tools"
    foreach ($folder in @("ffmpeg-591", "ffmpeg")) {
        $root = Join-Path $tools $folder
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $hits = @(Get-ChildItem -LiteralPath $root -Recurse -Filter "ffmpeg.exe" -ErrorAction SilentlyContinue |
            Where-Object { $_.Directory.Name -eq "bin" })
        foreach ($hit in $hits) {
            $probe = Join-Path $hit.DirectoryName "ffprobe.exe"
            if (-not (Test-Path -LiteralPath $probe)) { continue }
            if ((Test-LfsPointer $hit.FullName) -or (Test-LfsPointer $probe)) {
                $script:SawLfsPointer = $true
                continue
            }
            return $hit.FullName
        }
    }

    $onPath = Get-Command ffmpeg -ErrorAction SilentlyContinue
    $probeOnPath = Get-Command ffprobe -ErrorAction SilentlyContinue
    if ($onPath -and $probeOnPath) {
        return $onPath.Source
    }
    return $null
}

function New-AppShortcut([string]$Path, [string]$Target, [string]$Arguments, [string]$WorkDir, [int]$WindowStyle, [string]$Description) {
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir | Out-Null
    }
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = $Target
    $link.Arguments = $Arguments
    $link.WorkingDirectory = $WorkDir
    $link.WindowStyle = $WindowStyle
    $link.Description = $Description
    $link.Save()
}

Write-Step "Checking Python 3.14, Git, and FFmpeg"
$python = Find-Python314
if (-not $python) {
    Fail @"
Python 3.14 was not found.

Install it, close this window, open a new PowerShell, and run this script again:

  winget install --id Python.Python.3.14 -e
"@
}
Write-Host "Python: $python"

$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    Fail @"
Git was not found.

Install it, close this window, open a new PowerShell, and run this script again:

  winget install --id Git.Git -e
"@
}
Write-Host "Git: $($git.Source)"

if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot ".git"))) {
    Write-Host "This folder is not a git clone. The app can still be installed."
    Write-Host "update.ps1 needs a clone from GitHub so it can git pull."
}

$ffmpeg = Find-FfmpegPair
if (-not $ffmpeg) {
    $lfsHint = ""
    if ($script:SawLfsPointer) {
        $lfsHint = @"

The copy under tools\ffmpeg-591 is a Git LFS pointer, not the real program. From this folder run:

  git lfs install
  git lfs pull

"@
    }
    Fail @"
FFmpeg was not found. The app needs both ffmpeg.exe and ffprobe.exe.
$lfsHint
Install the full build, close this window, open a new PowerShell, and run this script again:

  winget install --id Gyan.FFmpeg -e

A real copy under tools\ffmpeg-591\ (bin\ffmpeg.exe and bin\ffprobe.exe) is also accepted.
Or set XRAIENHANCE_FFMPEG to ffmpeg.exe. ffprobe.exe must sit in that same folder, or set XRAIENHANCE_FFPROBE.
"@
}
Write-Host "FFmpeg: $ffmpeg"

$ui = Join-Path $RepoRoot "apps\xrai-ui.py"
if (-not (Test-Path -LiteralPath $ui)) {
    Fail "Could not find apps\xrai-ui.py. Run this script from a full copy of the project."
}

$venvDir = Join-Path $RepoRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvPythonw = Join-Path $venvDir "Scripts\pythonw.exe"

Write-Step "Setting up the virtual environment"
if (Test-Path -LiteralPath $venvPython) {
    Write-Host "Using the existing .venv"
} elseif (Test-Path -LiteralPath $venvDir) {
    Fail @"
.venv is already here but Scripts\python.exe is missing.
This script will not delete that folder. Move it aside, then run install.ps1 again.
"@
} else {
    & $python -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        Fail "Could not create .venv with Python 3.14."
    }
    Write-Host "Created .venv"
}

if (-not (Test-Path -LiteralPath $venvPythonw)) {
    Fail "The virtual environment has python.exe but not pythonw.exe, so the shortcut would leave a console open."
}

Write-Step "Installing Python packages"
& $venvPython -m pip install --disable-pip-version-check -r (Join-Path $RepoRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Fail "pip install failed. The shortcuts were not changed."
}

$onnxDir = Join-Path $RepoRoot "models\onnx"
$onnx = @()
if (Test-Path -LiteralPath $onnxDir) {
    $onnx = @(Get-ChildItem -LiteralPath $onnxDir -Filter "*.onnx" -ErrorAction SilentlyContinue)
}
if ($onnx.Count -eq 0) {
    Write-Host ""
    Write-Host "Note: models\onnx has no .onnx files. The window still opens."
    Write-Host "Those files are in this git repository. From this folder run: git pull"
    Write-Host "An enhance job needs the files listed in models\catalog.json."
}

Write-Step "Installing shortcuts"
$set = Get-ShortcutSet
$wscript = Join-Path $env:SystemRoot "System32\wscript.exe"
$launcher = Join-Path $RepoRoot "launch.vbs"
$update = Join-Path $RepoRoot "update.ps1"
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

if (-not (Test-Path -LiteralPath $launcher)) {
    Fail "launch.vbs is missing from the project folder."
}

# Window style 7 keeps the tiny script host minimized. pythonw itself has no console.
$launchArgs = "//nologo `"$launcher`""
New-AppShortcut -Path $set.Desktop -Target $wscript -Arguments $launchArgs -WorkDir $RepoRoot -WindowStyle 7 -Description $AppName
New-AppShortcut -Path $set.Launch -Target $wscript -Arguments $launchArgs -WorkDir $RepoRoot -WindowStyle 7 -Description $AppName

$updateArgs = "-NoExit -NoProfile -ExecutionPolicy Bypass -File `"$update`""
New-AppShortcut -Path $set.Update -Target $powershell -Arguments $updateArgs -WorkDir $RepoRoot -WindowStyle 1 -Description $UpdateName

Write-Host ""
Write-Host "Installed $AppName."
Write-Host "Desktop:    $($set.Desktop)"
Write-Host "Start Menu: $($set.Launch)"
Write-Host "Update:     $($set.Update)"
Write-Host ""
Write-Host "Double-click XRAI Enhance. No console window stays open."
Write-Host "To remove the shortcuts later:"
Write-Host "  powershell -ExecutionPolicy Bypass -File .\uninstall.ps1"

# Remove the XRAI Enhance Desktop and Start Menu shortcuts.
# Does not delete the project folder, .venv, models, or videos.
#Requires -Version 5.1
$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location -LiteralPath $RepoRoot

$AppName = "XRAI Enhance"
$UpdateName = "Update XRAI Enhance"
$desktop = [Environment]::GetFolderPath("Desktop")
$programs = [Environment]::GetFolderPath("Programs")
$menu = Join-Path $programs $AppName
$paths = @(
    (Join-Path $desktop "$AppName.lnk"),
    (Join-Path $menu "$AppName.lnk"),
    (Join-Path $menu "$UpdateName.lnk")
)

foreach ($path in $paths) {
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Force
        Write-Host "Removed $path"
    } else {
        Write-Host "Already gone: $path"
    }
}

if (Test-Path -LiteralPath $menu) {
    $left = @(Get-ChildItem -LiteralPath $menu -Force)
    if ($left.Count -eq 0) {
        Remove-Item -LiteralPath $menu -Force
        Write-Host "Removed $menu"
    }
}

Write-Host ""
Write-Host "Shortcuts removed. Delete this folder if you also want the app and its .venv gone."

# Put Kakapo in the Windows Start menu: a shortcut that runs Kakapo.ps1 (copied next to it in
# %LOCALAPPDATA%\Kakapo), which opens the studio that runs in WSL in a window of its own.
#   powershell -ExecutionPolicy Bypass -File Install-Shortcut.ps1 [-Distro Ubuntu] [-Folder ~/Kakapo] [-Port 8770]
# scripts/install.sh runs this when it is run inside WSL. -Dest and -Menu name other folders (the tests do).
param(
  [string]$Distro = "",
  [string]$Folder = "~/Kakapo",
  [int]$Port = 8770,
  [string]$Dest = "",
  [string]$Menu = ""
)
$ErrorActionPreference = "Stop"
if (-not $Dest) { $Dest = Join-Path $env:LOCALAPPDATA "Kakapo" }
if (-not $Menu) { $Menu = [Environment]::GetFolderPath("Programs") }
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
New-Item -ItemType Directory -Force -Path $Menu | Out-Null
$script = Join-Path $Dest "Kakapo.ps1"
Copy-Item -Force (Join-Path $PSScriptRoot "Kakapo.ps1") $script

$run = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`" -Folder `"$Folder`" -Port $Port"
if ($Distro) { $run += " -Distro `"$Distro`"" }
$file = Join-Path $Menu "Kakapo.lnk"
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($file)
$link.TargetPath = (Get-Command powershell.exe).Source
$link.Arguments = $run
$link.WorkingDirectory = $Dest
$link.Description = "Kakapo: the studio (in WSL) in a window of its own"
$link.Save()
Write-Output "made $file"

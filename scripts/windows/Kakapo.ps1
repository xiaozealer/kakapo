# Kakapo on Windows. The studio runs in WSL (Linux inside Windows; see the README); this opens it in a window of
# its own: Edge or Chrome in app mode, without tabs or address bar. It starts the studio in WSL unless one is running,
# and stops it again when the window closes (only a studio it started).
#   powershell -ExecutionPolicy Bypass -File Kakapo.ps1 [-Distro Ubuntu] [-Folder ~/Kakapo] [-Port 8770]
# Install-Shortcut.ps1 puts this in the Start menu. -Wsl and -Browser name other programs to use (the tests pass
# stand-ins); -Quiet prints what would be shown in a message box.
param(
  [string]$Distro = "",
  [string]$Folder = "~/Kakapo",
  [int]$Port = 8770,
  [string]$Wsl = "wsl.exe",
  [string]$Browser = "",
  [switch]$Quiet
)
$ErrorActionPreference = "Stop"

function Say([string]$text) {
  if ($Quiet) { Write-Output $text; return }
  Add-Type -AssemblyName System.Windows.Forms
  [void][System.Windows.Forms.MessageBox]::Show($text, "Kakapo")
}

function Find-Browser {
  if ($Browser) { return $Browser }
  $roots = @(${env:ProgramFiles(x86)}, $env:ProgramFiles, $env:LOCALAPPDATA) | Where-Object { $_ }
  foreach ($rel in @("Microsoft\Edge\Application\msedge.exe", "Google\Chrome\Application\chrome.exe")) {
    foreach ($root in $roots) {
      $path = Join-Path $root $rel
      if (Test-Path $path) { return $path }
    }
  }
  return $null
}

# the arguments that pick the WSL distribution (none: the default one)
function Wsl-Args { if ($Distro) { return @("-d", $Distro) } else { return @() } }

# Only stop the backend started by this particular window, even after a CLI restart.
$launchId = [Guid]::NewGuid().ToString("N")

# scripts/launch.sh in WSL with one command. Returns what it printed; $script:LaunchCode is its exit code.
function Invoke-Launch([string]$command) {
  $line = "KAKAPO_LAUNCH_ID=$launchId KAKAPO_NO_BROWSER=1 KAKAPO_PORT=$Port $Folder/scripts/launch.sh $command"
  $all = @(Wsl-Args) + @("-e", "bash", "-lc", $line)
  $old = $ErrorActionPreference
  $ErrorActionPreference = "Continue"  # what the program writes to its error stream is output here, not a failure
  $out = & $Wsl @all 2>&1 | ForEach-Object { "$_" }
  $script:LaunchCode = $LASTEXITCODE
  $ErrorActionPreference = $old
  return ($out -join "`n")
}

$exe = Find-Browser
if (-not $exe) {
  Say "Edge or Chrome was not found. Start the studio in WSL ($Folder/scripts/launch.sh start) and open http://localhost:$Port in your browser."
  exit 1
}

$out = Invoke-Launch "start"
if ($script:LaunchCode -ne 0) {
  Say ("Kakapo did not start.`n`n" + $out)
  exit 1
}
$owned = -not ($out -match "already running")  # launch.sh says so when the studio was running before

$keep = $null
try {
  # WSL can end a distribution's background programs once no wsl.exe is open on it: one stays open while the window is
  try { $keep = Start-Process -FilePath $Wsl -ArgumentList (@(Wsl-Args) + @("-e", "sleep", "2147483647")) -WindowStyle Hidden -PassThru } catch { }
  $data = Join-Path $env:LOCALAPPDATA "Kakapo\profile"  # the window's own browser profile: its end is the app's end
  New-Item -ItemType Directory -Force -Path $data | Out-Null
  $shown = @("--app=http://localhost:$Port/", "--user-data-dir=`"$data`"", "--no-first-run", "--no-default-browser-check", "--window-size=1320,860")
  Start-Process -FilePath $exe -ArgumentList $shown -Wait
} finally {
  if ($owned) { [void](Invoke-Launch "stop") }
  if ($keep -and -not $keep.HasExited) { try { $keep.Kill() } catch { } }
}
exit 0

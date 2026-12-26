#Requires -Version 7
# Updates an installed Kakapo Preview to the next version and back with the real installers, on a disposable GitHub
# runner only. Run from the repository root, after installing one signed build and building the next one.
# upgrade.mjs checks the signed package and starts its installer as the app does. This script checks what that left.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (!$IsWindows -or $env:GITHUB_ACTIONS -ne 'true' -or !$env:RUNNER_TEMP) { throw 'Run this on a disposable Windows GitHub runner.' }

$product = 'Kakapo Preview'
$userData = Join-Path $env:APPDATA 'kakapo-desktop'
$settings = Join-Path $userData 'Updates\updates.json'

# The installer records where it put the app, whether that is the default folder or one given with /D.
function Get-Registration {
  Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like "$product*" } | Select-Object -First 1
}
function Get-RegisteredVersion { try { (Get-Registration).DisplayVersion } catch { '' } } # Rewritten during an update.
$registration = Get-Registration
if (!$registration -or $registration.UninstallString -notmatch '^"([^"]+)"') { throw "$product is not installed for this user." }
$uninstaller = $Matches[1]
$install = Split-Path $uninstaller
$exe = Join-Path $install "$product.exe"
# The app looks for this exact name to decide that it can update itself.
if ((Split-Path $uninstaller -Leaf) -cne "Uninstall $product.exe" -or !(Test-Path -LiteralPath $uninstaller)) {
  throw "Unexpected uninstaller: $uninstaller"
}
if ($env:KAKAPO_TEST_RESOURCES -and
    [IO.Path]::GetFullPath($env:KAKAPO_TEST_RESOURCES) -ne [IO.Path]::GetFullPath((Join-Path $install 'resources'))) {
  throw "The earlier steps tested $env:KAKAPO_TEST_RESOURCES, but $install is registered."
}

function Get-ExeVersion {
  try {
    $info = (Get-Item -LiteralPath $exe -ErrorAction Stop).VersionInfo
    "$($info.ProductMajorPart).$($info.ProductMinorPart).$($info.ProductBuildPart)"
  } catch { '' } # Missing for a while during an update.
}
function Get-AppProcess {
  @(Get-CimInstance Win32_Process | Where-Object {
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith("$install\", [StringComparison]::OrdinalIgnoreCase)
  })
}
function Get-MainProcess { @(Get-AppProcess | Where-Object { $_.ExecutablePath -eq $exe -and $_.CommandLine -notlike '*--type=*' }) }
function Get-InstallerProcess {
  @(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'Kakapo*Desktop-Experimental.exe' -or $_.Name -eq 'old-uninstaller.exe' })
}
function Wait-Until([int]$seconds, [string]$failure, [scriptblock]$condition) {
  $deadline = [DateTime]::UtcNow.AddSeconds($seconds)
  while (!(& $condition)) {
    if ([DateTime]::UtcNow -ge $deadline) { throw $failure }
    Start-Sleep -Milliseconds 500
  }
}
# Only programs from the tested installation. Ask its windows to close first.
function Stop-App {
  foreach ($main in Get-MainProcess) {
    $process = Get-Process -Id $main.ProcessId -ErrorAction SilentlyContinue
    if ($process) { $null = $process.CloseMainWindow() }
  }
  for ($i = 0; $i -lt 20 -and @(Get-AppProcess).Count; $i++) { Start-Sleep -Milliseconds 500 }
  foreach ($left in Get-AppProcess) { Stop-Process -Id $left.ProcessId -Force -ErrorAction SilentlyContinue }
  Wait-Until 20 "$product did not close." { !@(Get-AppProcess).Count }
}

function Test-Editor([string]$version) {
  $python = Join-Path $install 'resources\runtime\python.exe'
  $bundled = & $python -I -B -X utf8 -c 'import kakapo; print(kakapo.__version__)'
  if ($LASTEXITCODE -or $bundled -ne $version) { throw "The bundled editor is '$bundled', not $version. Both have to change for the second build." }
  $folder = (New-Item -ItemType Directory -Path (Join-Path $env:RUNNER_TEMP "upgrade-smoke-$([Guid]::NewGuid().ToString().Substring(0, 8))")).FullName
  $output, $errors = (Join-Path $folder 'stdout.log'), (Join-Path $folder 'stderr.log')
  $before = @{ PATH = $env:PATH; TEMP = $env:TEMP; TMP = $env:TMP; KAKAPO_EXPECT_UPDATER = $env:KAKAPO_EXPECT_UPDATER }
  try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:TEMP = $env:TMP = $folder
    $env:KAKAPO_EXPECT_UPDATER = '1'
    $app = Start-Process $exe -ArgumentList '--smoke-test' -PassThru -RedirectStandardOutput $output -RedirectStandardError $errors
    $null = $app.Handle # Keeps the exit code readable.
    $done = $app.WaitForExit(160000)
  } finally { foreach ($name in $before.Keys) { [Environment]::SetEnvironmentVariable($name, $before[$name]) } }
  Get-Content -LiteralPath $output, $errors | Write-Host
  if (!$done) { throw "The $version smoke test timed out." }
  $app.WaitForExit()
  if ($app.ExitCode -or !(Select-String -Quiet -SimpleMatch 'Kakapo desktop smoke passed' -LiteralPath $output, $errors)) {
    throw "The $version smoke test failed with exit code $($app.ExitCode)."
  }
  Stop-App
}

function Install-Version([string]$from, [string]$version, [string[]]$arguments) {
  # An update replaces the folder. A file left from the old version could be loaded by the new one.
  $stale = Join-Path $install 'resources\runtime\from-the-old-version.py'
  Set-Content -LiteralPath $stale 'old'
  $clock = [Diagnostics.Stopwatch]::StartNew()
  & node desktop/test/upgrade.mjs @arguments
  if ($LASTEXITCODE) { throw "upgrade.mjs $arguments failed with exit code $LASTEXITCODE." }

  # The new program appears before the rest is copied. The registration and the end of the installer mark completion.
  Wait-Until 360 "The installer did not finish $version." {
    (Get-RegisteredVersion) -eq $version -and (Get-ExeVersion) -eq $version -and !@(Get-InstallerProcess).Count
  }
  Write-Host "Installed $version in $([int]$clock.Elapsed.TotalSeconds) s."
  if ((Get-Registration).UninstallString -notlike "`"$uninstaller`"*" -or !(Test-Path -LiteralPath $uninstaller)) { throw 'The update moved the installation.' }
  if (Test-Path -LiteralPath $stale) { throw 'Files from the old version are still installed.' }

  Wait-Until 90 "The installer did not open $version again (--force-run)." { @(Get-MainProcess).Count }
  $main = @(Get-MainProcess)[0]
  Write-Host "Opened by the installer: $($main.CommandLine)"
  Start-Sleep -Seconds 8
  if (!(Get-Process -Id $main.ProcessId -ErrorAction SilentlyContinue)) { throw "$version closed by itself after the update." }
  Stop-App

  foreach ($file in $kept.Keys) {
    if (!(Test-Path -LiteralPath $file) -or (Get-FileHash -LiteralPath $file).Hash -ne $kept[$file]) { throw "The update changed or removed $file." }
  }
  $saved = Get-Content -LiteralPath $settings -Raw | ConvertFrom-Json -AsHashtable
  Write-Host "Update settings: $($saved | ConvertTo-Json -Compress)"
  if ($saved.automatic -ne $false) { throw 'The update lost the saved preferences.' }
  if ($saved.ContainsKey('pending')) { throw "$version did not recognise its own update." }
  # upgrade.mjs records what it installs in this same file, and the app the installer opened has to settle it. After an
  # update it offers the version before it. After going back it does not, and skips the version it left.
  $expected = if ($arguments) { $null, "v$from" } else { "v$from", $null }
  if ($saved['previous'] -ne $expected[0] -or $saved['skipped'] -ne $expected[1]) { throw "$version recorded the wrong earlier version." }
  Test-Editor $version
}

$kept = @{}
try {
  $old = Get-ExeVersion
  if ($old -notmatch '^(\d+)\.(\d+)\.(\d+)$' -or $registration.DisplayVersion -ne $old) { throw "Unclear installed version: '$old' and '$($registration.DisplayVersion)'." }
  $new = "$($Matches[1]).$($Matches[2]).$([int]$Matches[3] + 1)"
  $source = (Get-Content desktop/package.json -Raw | ConvertFrom-Json).version
  if ($source -notin $old, $new) { throw "package.json is $source, but $old is installed." }
  if (Test-Path -LiteralPath (Join-Path $userData 'last-workspace.json')) { throw "$userData is already in use." }
  Write-Host "Testing $old to $new and back in $install."

  # A normal first launch. The Updates folder appears only if this build has a key and recognises its own installation.
  Stop-App
  $null = Start-Process $exe -PassThru
  Wait-Until 60 "$old did not turn its updater on. Was the first build made with KAKAPO_UPDATE_PUBLIC_KEY and KAKAPO_UPDATE_TAG?" {
    Test-Path -LiteralPath (Split-Path $settings)
  }
  Stop-App

  # What a user would lose: the workspaces, the remembered choice and the update preferences.
  $elsewhere = Join-Path $env:RUNNER_TEMP ('Kakapo upgrade ' + [char]0x97F3 + [char]0x9891)
  foreach ($workspace in (Join-Path $userData 'Workspace'), $elsewhere) {
    $file = Join-Path $workspace 'work\upgrade-sentinel.txt'
    $null = New-Item -ItemType Directory -Force -Path (Split-Path $file)
    Set-Content -LiteralPath $file ([Guid]::NewGuid().ToString())
    $kept[$file] = (Get-FileHash -LiteralPath $file).Hash
  }
  $choice = Join-Path $userData 'last-workspace.json'
  @{ mode = 'bundled'; workspace = $elsewhere } | ConvertTo-Json -Compress | Set-Content -LiteralPath $choice -Encoding utf8NoBOM
  $kept[$choice] = (Get-FileHash -LiteralPath $choice).Hash
  # With daily checks off, the opened app also leaves GitHub alone during the test.
  '{"automatic":false,"preview":false,"checked":0}' | Set-Content -LiteralPath $settings -Encoding utf8NoBOM

  Install-Version $old $new @()
  Install-Version $new $old @('--back')
  Write-Host "Kakapo Windows upgrade passed: $old to $new and back, launch, saved data and editor."
} catch {
  Write-Host "Failed: $_"
  Write-Host "Program '$(Get-ExeVersion)', registered as '$(Get-RegisteredVersion)'."
  # A silent NSIS installer can still wait on a message box that nobody sees.
  @(Get-InstallerProcess) + @(Get-AppProcess) | ForEach-Object {
    $process = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue
    Write-Host "Running: $($_.ProcessId) $($_.CommandLine) [$(if ($process) { $process.MainWindowTitle })]"
  }
  if (Test-Path -LiteralPath $settings) { Get-Content -LiteralPath $settings | Write-Host }
  throw
} finally {
  foreach ($left in Get-AppProcess) { Stop-Process -Id $left.ProcessId -Force -ErrorAction SilentlyContinue }
}

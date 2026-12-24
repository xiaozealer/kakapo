# Runs inside the Windows VM: powershell -File guest.ps1 test|open
param([string]$action)
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
$env:PATH = "C:\tools\node;C:\tools\uv;$env:PATH"
$env:UV_PYTHON_CACHE_DIR = 'C:\tools\uv-python'
$src = 'C:\kakapo'; $desktop = "$src\desktop"; $log = 'C:\tools\app.log'
function Check { if ($LASTEXITCODE) { throw "That step failed with exit status $LASTEXITCODE" } }

Get-Process 'Kakapo Preview' -ErrorAction Ignore | Stop-Process -Force
# Replace the source, keeping the installed Node packages.
New-Item -ItemType Directory -Force $desktop | Out-Null
Get-ChildItem $src -Force | Where-Object Name -ne desktop | Remove-Item -Recurse -Force
Get-ChildItem $desktop -Force | Where-Object Name -ne node_modules | Remove-Item -Recurse -Force
tar -xf "$HOME\source.tar" -C $src; Check
Set-Location $desktop
$lock = "$desktop\node_modules\.kakapo-lock"
if (!(Test-Path $lock) -or (Get-FileHash $lock).Hash -ne (Get-FileHash package-lock.json).Hash) {
  npm.cmd ci; Check
  Copy-Item package-lock.json $lock
}
npm.cmd run package -- --dir --x64; Check

# Commands arrive over SSH, which has no desktop. A task that runs as the signed-in user does.
$exe = "$desktop\dist\win-unpacked\Kakapo Preview.exe"
$flag = if ($action -eq 'test') { '--smoke-test' } else { '' }
foreach ($old in $log, "$log.exit") {
  if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old }
}
"@`"$exe`" $flag > $log 2>&1`r`n@> $log.exit echo %errorlevel%" | Out-File C:\tools\run.cmd -Encoding ascii
$task = @{ Action = New-ScheduledTaskAction -Execute cmd.exe -Argument '/c C:\tools\run.cmd'
  Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive }
Register-ScheduledTask kakapo @task -Force | Out-Null
Start-ScheduledTask kakapo
if ($action -ne 'test') { Start-Sleep 20; Get-Content $log -ErrorAction Ignore; exit }
for ($i = 0; $i -lt 180 -and !(Test-Path "$log.exit"); $i++) { Start-Sleep 1 }
Get-Content $log -ErrorAction Ignore
if (!(Test-Path "$log.exit")) { throw 'The app did not finish. Is the VM signed in? Try: vm.sh windows shot' }
$result = (Get-Content "$log.exit" -Raw)
if ($result -notmatch '^\s*0\s*$' -or !$result) { throw "Invalid or failed desktop exit status: $result" }
if (!(Select-String -LiteralPath $log -SimpleMatch 'Kakapo desktop smoke passed:' -Quiet)) {
  throw 'The editor did not confirm a save.'
}
exit 0

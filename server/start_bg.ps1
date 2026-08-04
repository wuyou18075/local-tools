param(
  [Parameter(Mandatory=$true)][string]$Python,
  [Parameter(Mandatory=$true)][string]$WorkDir,
  [string]$OpenBrowser = '1'
)
$ErrorActionPreference = 'Stop'
$WorkDir = (Resolve-Path -LiteralPath $WorkDir).Path
$logDir = Join-Path $WorkDir 'data\logs'
if (-not (Test-Path -LiteralPath $logDir)) {
  New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}
$out = Join-Path $logDir 'bridge_out.log'
$err = Join-Path $logDir 'bridge_err.log'
$pidFile = Join-Path $logDir 'bridge.pid'
$argList = @('-u', 'server\launcher_bridge.py', '--host', '127.0.0.1', '--port', '8760', '--auto-start')
if ($OpenBrowser -eq '0') { $argList += '--no-open' }
foreach ($f in @($out, $err)) {
  if (Test-Path -LiteralPath $f) {
    Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue
  }
}
$p = Start-Process -FilePath $Python -ArgumentList $argList -WorkingDirectory $WorkDir -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
Set-Content -LiteralPath $pidFile -Value $p.Id -Encoding ascii
Start-Sleep -Seconds 2
if ($p.HasExited) {
  Write-Host ("[ERROR] process exited early code=" + $p.ExitCode)
  foreach ($f in @($out, $err)) {
    if (Test-Path -LiteralPath $f) {
      Write-Host ("---- " + (Split-Path $f -Leaf) + " ----")
      Get-Content -LiteralPath $f -Encoding UTF8 -ErrorAction SilentlyContinue | Select-Object -Last 40 | ForEach-Object { Write-Host $_ }
    }
  }
  exit 1
}
Write-Host ("PID=" + $p.Id)
Write-Host "background OK"
exit 0

# Runs the evening MarketMind update. Called by Windows Task Scheduler (see schedule_daily.ps1).
# Usage: powershell -ExecutionPolicy Bypass -File scripts\run_daily.ps1 -Config configs\nse.yaml [-SyncNse]
# Steps (each logged; a failed step does not stop the next one):
#   1. NSE daily files + evening swing scan     2. NSE F&O bhavcopy + participant OI
#   3. today's 5-min candles for F&O stocks      4. settle any open live paper trades
param(
    [string]$Config = "configs\nse.yaml",
    [switch]$SyncNse
)
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force "data\state" | Out-Null
$log = "data\state\daily.log"
$env:PYTHONIOENCODING = "utf-8"
$daily = @("run", "marketmind", "daily", "-c", $Config)
if ($SyncNse) { $daily += "--sync-nse" }
$steps = @(
    $daily,
    @("run", "marketmind", "fo-sync"),
    @("run", "marketmind", "nse-holidays"),
    @("run", "marketmind", "ipo-gmp"),
    @("run", "marketmind", "intraday", "--download", "--fo"),
    @("run", "marketmind", "range-score"),
    @("run", "marketmind", "paper", "--settle")
)
$worst = 0
foreach ($s in $steps) {
    "==== $(Get-Date -Format s) marketmind $($s[2..($s.Count-1)] -join ' ')" | Out-File -Append -Encoding utf8 $log
    & uv @s *>&1 | Out-File -Append -Encoding utf8 $log
    if ($LASTEXITCODE -ne 0) { $worst = $LASTEXITCODE; "     (exit $LASTEXITCODE)" | Out-File -Append -Encoding utf8 $log }
}
exit $worst

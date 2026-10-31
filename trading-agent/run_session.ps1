# Runs one scheduled agent session headlessly.
# Usage: powershell -ExecutionPolicy Bypass -File run_session.ps1 -RunType PLAN
param(
  [Parameter(Mandatory = $true)]
  [ValidateSet("PLAN", "ENTRY", "MANAGE", "CLOSE", "JOURNAL", "WEEKLY")]
  [string]$RunType
)

$ErrorActionPreference = "Continue"
$Kit = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Kit
New-Item -ItemType Directory -Force -Path "$Kit\logs", "$Kit\reports" | Out-Null

$today = Get-Date -Format "yyyy-MM-dd"
$log = "$Kit\logs\$today-$RunType.log"

# Skip weekends and market holidays (except the Sunday WEEKLY review).
$cfg = Get-Content "$Kit\config.json" -Raw | ConvertFrom-Json
$dow = (Get-Date).DayOfWeek
if ($RunType -ne "WEEKLY") {
  if ($dow -eq "Saturday" -or $dow -eq "Sunday" -or $cfg.market_holidays -contains $today) {
    "$(Get-Date -Format s) market closed, skipping $RunType" | Out-File -Append $log
    exit 0
  }
}

# Owner kill switch: a file named STOP blocks every run except JOURNAL and WEEKLY.
if ((Test-Path "$Kit\STOP") -and ($RunType -notin @("JOURNAL", "WEEKLY", "MANAGE", "CLOSE"))) {
  "$(Get-Date -Format s) STOP file present, skipping $RunType" | Out-File -Append $log
  exit 0
}

$prompt = "RUN TYPE: $RunType. Today is $today. Follow CLAUDE.md exactly for this run type, then stop."

"===== $(Get-Date -Format s) START $RunType =====" | Out-File -Append $log
claude -p $prompt --max-turns 60 --output-format text 2>&1 | Out-File -Append $log
$code = $LASTEXITCODE
"===== $(Get-Date -Format s) END $RunType (exit $code) =====" | Out-File -Append $log

# Email: reports after JOURNAL/WEEKLY, failures, breaker trips, missing risk-gate heartbeat.
python tools/notify.py after-run --run-type $RunType --exit-code $code --log $log 2>&1 | Out-File -Append $log

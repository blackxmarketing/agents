# Registers the agent's Windows scheduled tasks (local time = Mountain).
# Run once from an elevated PowerShell in the kit folder:
#   powershell -ExecutionPolicy Bypass -File schedule_tasks.ps1
# Remove them later with:  powershell -ExecutionPolicy Bypass -File schedule_tasks.ps1 -Remove

param([switch]$Remove)

$Kit = Split-Path -Parent $MyInvocation.MyCommand.Path
$runs = @(
  @{ Name = "TradingAgent-PLAN";      Time = "6:45AM";  Type = "PLAN";    Days = "Weekdays" },
  @{ Name = "TradingAgent-ENTRY-AM";  Time = "8:00AM";  Type = "ENTRY";   Days = "Weekdays" },
  @{ Name = "TradingAgent-MANAGE";    Time = "10:30AM"; Type = "MANAGE";  Days = "Weekdays" },
  @{ Name = "TradingAgent-ENTRY-PM";  Time = "12:30PM"; Type = "ENTRY";   Days = "Weekdays" },
  @{ Name = "TradingAgent-CLOSE";     Time = "1:45PM";  Type = "CLOSE";   Days = "Weekdays" },
  @{ Name = "TradingAgent-JOURNAL";   Time = "2:30PM";  Type = "JOURNAL"; Days = "Weekdays" },
  @{ Name = "TradingAgent-WEEKLY";    Time = "4:00PM";  Type = "WEEKLY";  Days = "Sunday" }
)

foreach ($r in $runs) {
  if (Get-ScheduledTask -TaskName $r.Name -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $r.Name -Confirm:$false
  }
  if ($Remove) { Write-Host "Removed $($r.Name)"; continue }

  $action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Kit\run_session.ps1`" -RunType $($r.Type)" `
    -WorkingDirectory $Kit
  if ($r.Days -eq "Weekdays") {
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $r.Time
  } else {
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At $r.Time
  }
  $settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
  Register-ScheduledTask -TaskName $r.Name -Action $action -Trigger $trigger -Settings $settings `
    -Description "Claude trading agent: $($r.Type)" -RunLevel Limited | Out-Null
  Write-Host "Scheduled $($r.Name) at $($r.Time) ($($r.Days))"
}

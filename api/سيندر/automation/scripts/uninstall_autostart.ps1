$ErrorActionPreference = "Stop"
$TaskName = "WhatsAppSenderAutomation"

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $task) {
    Write-Host "Scheduled Task '$TaskName' is not installed." -ForegroundColor Yellow
    exit 0
}

try {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
} catch {}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Scheduled Task '$TaskName' removed." -ForegroundColor Green

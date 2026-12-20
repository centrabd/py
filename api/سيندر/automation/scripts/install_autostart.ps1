param(
    [switch]$StartNow
)

$ErrorActionPreference = "Stop"

$TaskName = "WhatsAppSenderAutomation"
$AutomationDir = Split-Path -Parent $PSScriptRoot
$AppPath = Join-Path $AutomationDir "app.py"

$PywPath = "C:\Program Files\Python312\pythonw.exe"
if (-not (Test-Path -LiteralPath $PywPath)) {
    $cmd = Get-Command pyw -ErrorAction SilentlyContinue
    if ($cmd) {
        $PywPath = $cmd.Source
        $Arguments = "-3 `"$AppPath`""
    } else {
        throw "Could not find pythonw.exe or pyw.exe"
    }
} else {
    $Arguments = "`"$AppPath`""
}

$Action = New-ScheduledTaskAction -Execute $PywPath -Argument $Arguments -WorkingDirectory $AutomationDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 0)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "WhatsApp Web Automation Sender Background Service" `
    -Force | Out-Null

Write-Host "Scheduled Task '$TaskName' installed successfully for user $env:USERNAME." -ForegroundColor Green
Write-Host "Dashboard URL: http://127.0.0.1:8765" -ForegroundColor Cyan

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Task started." -ForegroundColor Green
}

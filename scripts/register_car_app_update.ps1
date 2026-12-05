<#
Registers "AI-HQ Car App Update". Every 15 minutes it brings merged fixes to the phone app: it pulls main
into this checkout, restarts the car app when app code changed and nobody is using it, and starts the app
if it is not running. Logic and safety rules: agents/automotive_sales/app/updater.py.

No admin rights needed. It runs with pythonw.exe, so no window appears.
Pause (car app updates only):  New-Item <repo>\data\car_app\STOP
Run once now:  Start-ScheduledTask -TaskName "AI-HQ Car App Update"
Log:           <repo>\logs\car_app_update.log
Remove:        Unregister-ScheduledTask -TaskName "AI-HQ Car App Update" -Confirm:$false

Run from the checkout the car app runs from (the main checkout):
    powershell -ExecutionPolicy Bypass -File scripts\register_car_app_update.ps1
#>
param(
    [int]$EveryMinutes = 15,
    [string]$Python = (Get-Command python).Source
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path (Split-Path -Parent $Python) "pythonw.exe"
if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $Python }
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m agents.automotive_sales.app.updater" `
    -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName "AI-HQ Car App Update" -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force `
    -Description "Pulls merged fixes into the car app's checkout and restarts the app when idle (agents/automotive_sales/app/updater.py)." |
    Out-Null
Write-Output "Registered 'AI-HQ Car App Update' (every $EveryMinutes minutes, from $repo)."

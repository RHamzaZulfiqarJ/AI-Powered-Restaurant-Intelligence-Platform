<#
.SYNOPSIS
  Removes the auto-start of the restaurant system (Module 3.16).

.DESCRIPTION
  Stops and removes the two Task Scheduler tasks of install_autostart.ps1. Their programs
  are stopped too. With -RemoveFiles also deletes deploy\server (the installed copy of the
  server, including its appsettings.Local.json). The database and logs are kept.

.EXAMPLE
  .\scripts\service\uninstall_autostart.ps1 -DryRun
  .\scripts\service\uninstall_autostart.ps1 -RemoveFiles
#>
[CmdletBinding()]
param(
    [switch] $RemoveFiles,
    [switch] $DryRun
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$deploy = Join-Path $root "deploy\server"

foreach ($name in @("RestaurantMonitor Pipeline", "RestaurantMonitor Server")) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($null -eq $task) { Write-Host "- Task '$name': not installed"; continue }
    Write-Host "- Stop and remove task '$name'"
    if (-not $DryRun) {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
    }
}

# the programs the tasks kept running (their command lines name run_forever.ps1 and deploy\server)
$started = Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and ($_.CommandLine -like "*run_forever.ps1*" -or $_.CommandLine -like "*$deploy*")
}
foreach ($p in $started) {
    Write-Host "- Stop process $($p.ProcessId) ($($p.Name))"
    if (-not $DryRun) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
}

if ($RemoveFiles -and (Test-Path $deploy)) {
    Write-Host "- Delete $deploy"
    if (-not $DryRun) { Remove-Item -Recurse -Force $deploy }
}
Write-Host $(if ($DryRun) { "Dry run: nothing was changed." } else { "Done. The database and the logs are kept." })

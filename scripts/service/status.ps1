<#
.SYNOPSIS
  Is the restaurant system running? (Module 3.16)

.DESCRIPTION
  Shows the auto-start tasks, whether the server answers, whether the pipeline's local API
  answers, and the last lines of their logs.
#>
param(
    [int] $Port = 5100,
    [int] $PipelinePort = 8000,
    [int] $Lines = 5
)

$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

Write-Host "Tasks"
foreach ($name in @("RestaurantMonitor Server", "RestaurantMonitor Pipeline")) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($null -eq $task) { Write-Host "  $name : not installed"; continue }
    $info = Get-ScheduledTaskInfo -TaskName $name
    Write-Host ("  {0} : {1} (last started {2}, result {3})" -f $name, $task.State, $info.LastRunTime, $info.LastTaskResult)
}

function Test-Url([string] $label, [string] $url) {
    try {
        $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5
        Write-Host "  $label : answers ($($r.StatusCode)) at $url"
    }
    catch {
        Write-Host "  $label : no answer at $url"
    }
}

Write-Host "Services"
Test-Url "server  " "http://localhost:$Port/account/login"
Test-Url "pipeline" "http://localhost:$PipelinePort/api/health"

foreach ($name in @("server", "pipeline")) {
    $log = Join-Path $root "logs\$name.log"
    if (Test-Path $log) {
        Write-Host "Last lines of logs\$name.log"
        Get-Content -Path $log -Tail $Lines | ForEach-Object { Write-Host "  $_" }
    }
}

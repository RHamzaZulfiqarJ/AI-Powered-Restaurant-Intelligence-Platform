<#
.SYNOPSIS
  Starts the whole restaurant system for a demonstration (Module 3.16).

.DESCRIPTION
  Opens two windows - the ASP.NET Core server and the Python pipeline (by default on the
  stock clip, camera cam01) - waits until the server answers, opens the dashboard in the
  browser and prints the walkthrough (docs/demo.md). Close the windows to stop.
  Uses the GPU (the pipeline): run it yourself.

.EXAMPLE
  .\scripts\demo\run_demo.ps1                  # stock clip
  .\scripts\demo\run_demo.ps1 -Camera ipcam    # your phone camera
#>
param(
    [string] $Camera = "cam01",
    [int] $Port = 5100,
    [string] $Python = (Join-Path $env:USERPROFILE ".conda\envs\yolo26\python.exe")
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$url = "http://localhost:$Port"

Write-Host "Starting the server ..."
Start-Process powershell.exe -WorkingDirectory (Join-Path $root "server") -ArgumentList @(
    "-NoExit", "-Command", "`$host.UI.RawUI.WindowTitle = 'Restaurant server'; dotnet run --project RestaurantServer"
)
$deadline = (Get-Date).AddMinutes(3)
while ($true) {
    try {
        if ((Invoke-WebRequest -Uri "$url/account/login" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) { break }
    }
    catch { }
    if ((Get-Date) -gt $deadline) { throw "The server did not answer at $url within 3 minutes (see its window)" }
    Start-Sleep -Seconds 2
}

Write-Host "Starting the pipeline (camera $Camera) ..."
Start-Process powershell.exe -WorkingDirectory $root -ArgumentList @(
    "-NoExit", "-Command",
    "`$host.UI.RawUI.WindowTitle = 'Restaurant pipeline'; `$env:PYTHONNOUSERSITE = '1'; & '$Python' main.py --camera $Camera"
)
Start-Sleep -Seconds 5
Start-Process $url

Write-Host ""
Write-Host "Demo walkthrough (docs/demo.md):"
Write-Host "  1. Live      sign in; summary, video (faces blurred), table map, cards with timers, alerts bar"
Write-Host "  2. Analytics the period's figures, the heatmap, stay by party size, alerts of the period"
Write-Host "  3. Layout    move a table, Save, 'in use'; then More > Back to the automatic layout"
Write-Host "  4. Settings  switch an alert off and on; the users list"
Write-Host "  5. Outage    close the server window for 30 s, start it again (dotnet run --project RestaurantServer"
Write-Host "               in server\): the pipeline sends what it held back; the alert clears"
Write-Host "  6. Check     & '$Python' scripts\integration\compare_history.py"
Write-Host "Record the screen with Windows Game Bar: Win+Alt+R to start and stop."

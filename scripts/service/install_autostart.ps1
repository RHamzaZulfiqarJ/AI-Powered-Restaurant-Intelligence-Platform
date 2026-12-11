<#
.SYNOPSIS
  Starts the restaurant system by itself with Windows (Module 3.16): the ASP.NET Core
  server and the Python pipeline, each kept running by run_forever.ps1.

.DESCRIPTION
  1. Publishes the server (Release) to deploy\server (git-ignored).
  2. Writes deploy\server\appsettings.Local.json from the server's user secrets (pipeline
     keys, video address, connection string...), readable by your account only; an installed
     server runs as "Production", where user secrets are not read. Values are never printed.
  3. Registers two Task Scheduler tasks:
       "RestaurantMonitor Server"    dotnet deploy\server\RestaurantServer.dll
       "RestaurantMonitor Pipeline"  python main.py --camera <Camera>   (30 s later)
     Both start when you sign in to Windows (default), or with -AtStartup when Windows
     starts, before anyone signs in (asks for your Windows password once; Task Scheduler
     keeps it). Logs: logs\server.log and logs\pipeline.log.

  Run it again after updating the code: it publishes again and replaces the tasks.
  Needs: the .NET SDK, the yolo26 environment, SQL Server LocalDB (or the connection
  string of another SQL Server in the user secrets). Undo: uninstall_autostart.ps1.

.EXAMPLE
  .\scripts\service\install_autostart.ps1 -DryRun          # shows what it would do
  .\scripts\service\install_autostart.ps1 -Camera ipcam
#>
[CmdletBinding()]
param(
    [string] $Camera = "ipcam",
    [int] $Port = 5100,
    [switch] $ListenOnNetwork,   # reachable from phones and other computers (trusted network)
    [switch] $AtStartup,         # start with Windows, before anyone signs in
    [switch] $DryRun,            # show the steps, change nothing
    [string] $Python = (Join-Path $env:USERPROFILE ".conda\envs\yolo26\python.exe")
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$serverProject = Join-Path $root "server\RestaurantServer"
$deploy = Join-Path $root "deploy\server"
$localSettings = Join-Path $deploy "appsettings.Local.json"
$runForever = Join-Path $PSScriptRoot "run_forever.ps1"
$logs = Join-Path $root "logs"
$user = "$env:USERDOMAIN\$env:USERNAME"
$serverTask = "RestaurantMonitor Server"
$pipelineTask = "RestaurantMonitor Pipeline"
$hostName = if ($ListenOnNetwork) { "0.0.0.0" } else { "localhost" }

function Write-Step([string] $text) { Write-Host "- $text" }
function Stop-Install([string] $text) { Write-Host "Not installed: $text" -ForegroundColor Red; exit 1 }

Write-Host ("Restaurant monitor: auto-start" + $(if ($DryRun) { " (dry run: nothing is changed)" } else { "" }))

# ------------------------------------------------------------------ checks
if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) { Stop-Install "the .NET SDK (dotnet) is not installed" }
if (-not (Test-Path $Python)) { Stop-Install "no Python at $Python (use -Python <path to the yolo26 python.exe>)" }
if (-not (Test-Path (Join-Path $root "main.py"))) { Stop-Install "main.py not found in $root" }
$localDb = & sqllocaldb info MSSQLLocalDB 2>$null
if (-not $localDb) { Write-Host "  Note: LocalDB not found; the server then needs ConnectionStrings:Restaurant in its user secrets." }

# ------------------------------------------------------------------ 1. publish
Write-Step "Publish the server (Release) to $deploy"
if (-not $DryRun) {
    & dotnet publish $serverProject -c Release -o $deploy --nologo -v quiet
    if ($LASTEXITCODE -ne 0) { Stop-Install "dotnet publish failed (exit code $LASTEXITCODE)" }
}

# ------------------------------------------------------------------ 2. local settings
$secrets = [ordered]@{}
foreach ($line in (& dotnet user-secrets list --project $serverProject 2>$null)) {
    if ($line -match '^\s*(.+?)\s*=\s*(.*)$') { $secrets[$Matches[1]] = $Matches[2] }
}
$keys = @($secrets.Keys | Where-Object { $_ -like "Pipelines:*:Key" })
if ($keys.Count -eq 0) {
    Stop-Install "no pipeline key in the server's user secrets (dotnet user-secrets --project server\RestaurantServer set ""Pipelines:restaurant-01:Key"" ""<key>"")"
}
Write-Step ("Write $localSettings with: " + (($secrets.Keys | Sort-Object) -join ", ") + " (values not shown)")
if (-not $DryRun) {
    New-Item -ItemType Directory -Force -Path $deploy | Out-Null
    ($secrets | ConvertTo-Json) | Set-Content -Path $localSettings -Encoding UTF8
    # your account only (the file holds the pipeline keys)
    & icacls $localSettings /inheritance:r /grant:r "${user}:(R,W)" | Out-Null
}

# ------------------------------------------------------------------ 3. tasks
$trigger = if ($AtStartup) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn -User $user }
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew

function New-Action([string] $name, [string] $file, [string] $arguments, [string] $directory, [string] $environment) {
    $line = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runForever`" -Name $name " +
        "-FilePath `"$file`" -ArgumentLine `"$arguments`" -WorkingDirectory `"$directory`" " +
        "-LogDir `"$logs`" -Environment `"$environment`""
    return New-ScheduledTaskAction -Execute "powershell.exe" -Argument $line -WorkingDirectory $directory
}

$serverAction = New-Action "server" "dotnet" "RestaurantServer.dll" $deploy `
    "ASPNETCORE_ENVIRONMENT=Production;ASPNETCORE_URLS=http://${hostName}:$Port"
$pipelineAction = New-Action "pipeline" $Python "main.py --camera $Camera" $root "PYTHONNOUSERSITE=1"
$when = if ($AtStartup) { "when Windows starts" } else { "when $user signs in" }

$credential = $null
if ($AtStartup -and -not $DryRun) {
    $credential = Get-Credential -UserName $user -Message "Your Windows password (Task Scheduler keeps it to start the system before anyone signs in)"
}

foreach ($task in @(
        @{ Name = $serverTask; Action = $serverAction; Delay = $null; What = "server on http://${hostName}:$Port" },
        @{ Name = $pipelineTask; Action = $pipelineAction; Delay = "PT30S"; What = "pipeline, camera $Camera, 30 s after" })) {
    Write-Step "Task '$($task.Name)': the $($task.What), $when; restarted if it stops"
    if ($DryRun) { continue }
    $taskTrigger = $trigger.Clone()
    if ($task.Delay) { $taskTrigger.Delay = $task.Delay }
    $common = @{ TaskName = $task.Name; Action = $task.Action; Trigger = $taskTrigger; Settings = $settings; Force = $true
        Description = "Restaurant monitor (scripts\service\install_autostart.ps1)" }
    if ($credential) {
        Register-ScheduledTask @common -User $user -Password $credential.GetNetworkCredential().Password | Out-Null
    }
    else {
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask @common -Principal $principal | Out-Null
    }
}

Write-Host ""
if ($DryRun) {
    Write-Host "Dry run: nothing was changed. Run again without -DryRun to install."
}
else {
    Write-Host "Installed. Start now without restarting Windows:"
    Write-Host "  Start-ScheduledTask -TaskName '$serverTask'; Start-ScheduledTask -TaskName '$pipelineTask'"
    Write-Host "Check: .\scripts\service\status.ps1    Undo: .\scripts\service\uninstall_autostart.ps1"
}

<#
.SYNOPSIS
  Keeps one program running: starts it, and starts it again after it stops (Module 3.16).

.DESCRIPTION
  Used by the auto-start tasks of install_autostart.ps1, one per service. The program's
  output (standard output and errors) goes to <LogDir>\<Name>.log as it is written; the
  log is rotated at 10 MB (3 older files kept). When the program stops, for whatever
  reason, this waits RestartDelaySeconds and starts it again. MaxRestarts limits the
  restarts (0: no limit, the default).

.EXAMPLE
  .\run_forever.ps1 -Name server -FilePath dotnet -ArgumentLine "RestaurantServer.dll" `
      -WorkingDirectory C:\app\deploy\server -Environment "ASPNETCORE_ENVIRONMENT=Production"
#>
param(
    [Parameter(Mandatory = $true)] [string] $Name,
    [Parameter(Mandatory = $true)] [string] $FilePath,
    [string] $ArgumentLine = "",
    [string] $WorkingDirectory = (Get-Location).Path,
    [string] $LogDir = (Join-Path (Get-Location).Path "logs"),
    [int] $RestartDelaySeconds = 10,
    [int] $MaxRestarts = 0,
    # NAME=value pairs separated by ';' (set for the program only)
    [string] $Environment = ""
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$log = Join-Path $LogDir "$Name.log"

foreach ($pair in ($Environment -split ';' | Where-Object { $_ -match '=' })) {
    $key, $value = $pair -split '=', 2
    [Environment]::SetEnvironmentVariable($key.Trim(), $value, "Process")
}

function Write-Line([string] $text) {
    $stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $log -Value "[$stamp] [run_forever] $text" -Encoding UTF8
}

function Step-LogFiles {
    if ((Test-Path $log) -and ((Get-Item $log).Length -gt 10MB)) {
        for ($i = 3; $i -ge 1; $i--) {
            $newer = if ($i -eq 1) { $log } else { "$log.$($i - 1)" }
            if (Test-Path $newer) { Move-Item -Force $newer "$log.$i" }
        }
    }
}

$restarts = 0
while ($true) {
    Step-LogFiles
    Write-Line "starting $FilePath $ArgumentLine (in $WorkingDirectory)"
    Push-Location $WorkingDirectory
    try {
        # cmd appends both output streams to the log as they are written
        cmd /c "`"$FilePath`" $ArgumentLine >> `"$log`" 2>&1"
        $exit = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    Write-Line "stopped (exit code $exit)"
    if ($MaxRestarts -gt 0 -and $restarts -ge $MaxRestarts) {
        Write-Line "not started again (MaxRestarts $MaxRestarts reached)"
        break
    }
    $restarts++
    Write-Line "starting again in $RestartDelaySeconds s (restart $restarts)"
    Start-Sleep -Seconds $RestartDelaySeconds
}

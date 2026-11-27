# Restarts the bot when its heartbeat is stale (>180 s) or its process is gone. Run by the cdbot-watchdog task.
# -DryRun: print what would happen, change nothing. -Db / -PidFile: point at scratch files (tests).
param([switch]$DryRun, [string]$Db, [string]$PidFile)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not $PidFile) { $PidFile = Join-Path $root 'data\bot.pid' }
$logFile = Join-Path $root 'data\watchdog.log'
New-Item -ItemType Directory -Force (Split-Path $logFile) | Out-Null

function Write-Log($msg) {
    $line = "{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $msg
    if ($DryRun) { Write-Host "[DryRun] $line" } else { Add-Content -Path $logFile -Value $line -Encoding UTF8 }
}

function Send-Toast($msg) {
    try {
        if (Get-Module -ListAvailable -Name BurntToast) {
            Import-Module BurntToast
            New-BurntToastNotification -Text 'cdbot watchdog', $msg
        } else {
            msg $env:USERNAME $msg
        }
    } catch { Write-Log "toast failed: $($_.Exception.Message)" }  # never break the restart
}

Set-Location $root
$hbArgs = @('-m', 'cdbot.cli', 'heartbeat-age')
if ($Db) { $hbArgs += @('--db', $Db) }
$age = $null
try {
    $out = (& $py @hbArgs 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -eq 0 -and $out -match '^\d+$') { $age = [int]$out }  # "none" / error -> stale
} catch { }

$botPid = $null
if (Test-Path $PidFile) { $botPid = [int](Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1) }
$proc = if ($botPid) { Get-Process -Id $botPid -ErrorAction SilentlyContinue } else { $null }
$alive = $proc -and $proc.ProcessName -like 'python*'

if ($alive -and $null -ne $age -and $age -le 180) { Write-Host "ok: pid $botPid, heartbeat ${age}s ago"; exit 0 }

$reason = "heartbeat age=$(if ($null -eq $age) { 'none' } else { "${age}s" }), pid=$botPid alive=$([bool]$alive)"
if ($alive) {  # running but not beating: hung
    Write-Log "$reason -> stopping hung pid $botPid"
    if (-not $DryRun) { Stop-Process -Id $botPid -Force }
}
Write-Log "$reason -> starting bot"
if ($DryRun) { exit 0 }

# claude.exe lives in ~\.local\bin; a scheduled task's PATH may lack it
$env:PATH = "$env:USERPROFILE\.local\bin;$env:PATH"
$p = Start-Process -FilePath $py -ArgumentList '-m', 'cdbot.cli', 'run', '--mode', 'paper' `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru
Write-Log "started pid $($p.Id)"
Send-Toast "cdbot restarted ($reason)"

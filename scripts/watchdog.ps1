# Restarts the bot when its heartbeat is stale (>180 s) or its process is gone, and keeps the local dashboard
# (http://127.0.0.1:8787) running. Run by the cdbot-watchdog task.
# -DryRun: print what would happen, change nothing. -Db / -PidFile / -GraceMinutes: scratch overrides (tests).
# -Config / -WebPort: run a second bot from another folder (e.g. the 15m experiment) without clashing.
param([switch]$DryRun, [string]$Db, [string]$PidFile, [int]$GraceMinutes = 10, [string]$Config, [int]$WebPort = 8787)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not $PidFile) { $PidFile = Join-Path $root 'data\bot.pid' }
$logFile = Join-Path $root 'data\watchdog.log'
$cfgArg = if ($Config) { "--config `"$(Join-Path $root $Config)`" " } else { '' }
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

# Created through WMI so the child lives outside the task's job object: the task's 5-min time limit and
# IgnoreNew must only ever apply to this script. WMI does not pass our PATH; the bot finds claude.exe itself.
function Start-Hidden($cmd) {
    $si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
    Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $cmd; CurrentDirectory = $root; ProcessStartupInformation = $si }
}

Set-Location $root

# dashboard (read-only, stateless): keep one running on 127.0.0.1:8787; independent of the bot checks below
try {
    $web = Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*$root\*cdbot.cli*web*" }  # this folder's dashboard only
    if (-not $web) {
        Write-Log "dashboard not running -> starting"
        if (-not $DryRun) {
            $w = Start-Hidden "`"$py`" -m cdbot.cli $($cfgArg)web --port $WebPort"
            if ($w.ReturnValue -ne 0) { Write-Log "dashboard start FAILED ($($w.ReturnValue))" } else { Write-Log "dashboard started pid $($w.ProcessId)" }
        }
    }
} catch { Write-Log "dashboard check failed: $($_.Exception.Message)" }  # never block the bot checks

$hbArgs = @('-m', 'cdbot.cli', 'heartbeat-age')
if ($Db) { $hbArgs += @('--db', $Db) }
$age = $null  # $null = no heartbeat at all
try {
    $out = (& $py @hbArgs 2>&1 | Out-String).Trim()
    $code = $LASTEXITCODE
} catch { $out = $_.Exception.Message; $code = -1 }
if ($code -eq 0 -and $out -match '^\d+$') { $age = [int]$out }
elseif (-not ($code -eq 1 -and $out -eq 'none')) {
    # never kill a possibly healthy bot because the check itself failed
    Write-Log "heartbeat-age failed (exit $code): $out -> doing nothing"
    if (-not $DryRun) { Send-Toast "cdbot watchdog: heartbeat check failed (exit $code), bot not checked" }
    exit 0
}

# the bot = the pid in bot.pid, but only if that pid is really "cdbot.cli run" (pids get reused)
$botPid = $null; $bot = $null
try {
    if (Test-Path $PidFile) {
        $botPid = [int](Get-Content $PidFile -TotalCount 1)
        $bot = Get-CimInstance Win32_Process -Filter "ProcessId=$botPid" -ErrorAction SilentlyContinue
        if ($bot -and -not ($bot.CommandLine -like '*cdbot.cli*' -and $bot.CommandLine -like '* run*')) {
            Write-Log "pid $botPid is not the bot ($($bot.Name)), leaving it alone"
            $bot = $null
        }
    }
} catch { Write-Log "unreadable pid file: $($_.Exception.Message)" }

if ($bot) {
    $up = (Get-Date) - $bot.CreationDate
    # startup (REST + backfill) takes a while before the first heartbeat; the old heartbeat in the DB is stale
    if ($up.TotalMinutes -lt $GraceMinutes) { Write-Host "ok: pid $botPid started $([int]$up.TotalSeconds)s ago, grace period"; exit 0 }
    if ($null -ne $age -and $age -le 180) { Write-Host "ok: pid $botPid, heartbeat ${age}s ago"; exit 0 }
}
# a fresh heartbeat means some bot is alive even if bot.pid is missing or wrong: never start a second one
if (-not $bot -and $null -ne $age -and $age -le 180) {
    Write-Log "heartbeat ${age}s ago but pid file gives no bot (pid=$botPid) -> not starting another"
    exit 0
}

$reason = "heartbeat age=$(if ($null -eq $age) { 'none' } else { "${age}s" }), pid=$botPid bot-alive=$([bool]$bot)"
if ($bot) {  # running but not beating: hung
    Write-Log "$reason -> stopping hung pid $botPid"
    if (-not $DryRun) {
        try { Stop-Process -Id $botPid -Force } catch { Write-Log "stop failed (already gone?): $($_.Exception.Message)" }
    }
}
Write-Log "$reason -> starting bot"
if ($DryRun) { exit 0 }

$r = Start-Hidden "`"$py`" -m cdbot.cli $($cfgArg)run --mode paper"
if ($r.ReturnValue -ne 0) { Write-Log "start FAILED, Win32_Process.Create returned $($r.ReturnValue)"; exit 1 }
Write-Log "started pid $($r.ProcessId)"
Send-Toast "cdbot restarted ($reason)"

# Natapp startup - local services + natapp tunnels (domestic, no Cloudflare needed)
$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ROOT

$CONF = Join-Path $ROOT "natapp.conf"
$LOG_DIR = "$env:TEMP\natapp_tunnels"
New-Item -ItemType Directory -Force -Path $LOG_DIR | Out-Null

function Write-Step($msg) { Write-Host "  $msg" -ForegroundColor Gray }
function Write-OK($msg)   { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "  [WARN] $msg" -ForegroundColor Yellow }
function Write-Err($msg)  { Write-Host "  [ERROR] $msg" -ForegroundColor Red }

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  BullySim - Public Launch (natapp)" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""

# ============================================================
# 1. Read config (tokens are credentials - never commit natapp.conf)
# ============================================================
Write-Step "Reading natapp.conf..."

if (-not (Test-Path $CONF)) {
    Write-Err "natapp.conf not found"
    Write-Host "  Copy natapp.conf.example to natapp.conf, then paste your tunnel authtokens" -ForegroundColor Yellow
    Write-Host "  from https://natapp.cn/tunnel/lists" -ForegroundColor Yellow
    pause; exit 1
}

$cfg = @{}
foreach ($line in @(Get-Content $CONF)) {
    if ($line -match '^\s*([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$') { $cfg[$Matches[1].ToUpper()] = $Matches[2] }
}

# Keys must be strings: an OrderedDictionary with int keys hits PowerShell's
# positional indexer and throws ArgumentOutOfRangeException instead of storing.
$services = [ordered]@{ '5000' = "fin_ver"; '5001' = "noreset" }
$tokens = [ordered]@{}
$addrs = @{}
foreach ($port in $services.Keys) {
    $val = $cfg["TOKEN_$port"]
    if ($val) { $tokens[$port] = $val }
}
if ($tokens.Count -eq 0) {
    Write-Err "No TOKEN_5000 / TOKEN_5001 filled in natapp.conf"
    pause; exit 1
}
foreach ($port in $tokens.Keys) {
    $t = $tokens[$port]
    # natapp v3 has no -addr flag (it only accepts -authtoken/-config/-log/-loglevel/
    # -service), so the origin address is whatever the tunnel's 本地端口 says in the
    # natapp dashboard. ADDR_ is kept only to echo what the dashboard must contain.
    $a = $cfg["ADDR_$port"]
    if (-not $a) { $a = "127.0.0.1:$port" }
    $addrs[$port] = $a
    Write-OK "port $port token: $($t.Substring(0, [Math]::Min(4, $t.Length)))*** (dashboard 本地端口 must be $port)"
}

# ============================================================
# 2. Locate natapp.exe (client download needs a logged-in browser session)
# ============================================================
Write-Step "Locating natapp.exe..."

$candidates = @()
if ($cfg["NATAPP_EXE"]) { $candidates += $cfg["NATAPP_EXE"] }
$candidates += (Join-Path $ROOT "natapp\natapp.exe")
$candidates += (Join-Path $ROOT "natapp.exe")
$cmd = Get-Command natapp -ErrorAction SilentlyContinue
if ($cmd) { $candidates += $cmd.Source }

$exe = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $exe) {
    Write-Err "natapp.exe not found"
    Write-Host "  Download the client while logged in at https://natapp.cn (v3.0.6), then either" -ForegroundColor Yellow
    Write-Host "  put it in <project>\natapp\natapp.exe or set NATAPP_EXE= in natapp.conf." -ForegroundColor Yellow
    Write-Host "  Official one-liner (it writes natapp.exe into the folder you run it from):" -ForegroundColor Yellow
    Write-Host '    powershell -c "irm ''https://natapp.cn/get.ps1?authtoken=<token>'' | iex"' -ForegroundColor Gray
    pause; exit 1
}
Write-OK "natapp.exe: $exe"

# ============================================================
# 3. Make sure the local services answer - WITHOUT killing python
# ============================================================
Write-Step "Checking local services..."

$startedProcs = @()
foreach ($port in $tokens.Keys) {
    $code = (curl.exe -s -o "NUL" -m 4 -w "%{http_code}" "http://127.0.0.1:$port" 2>$null)
    if ($code -match '^2\d\d$') {
        Write-OK "port $port already serving ($($services[$port])), reusing it"
        continue
    }
    $dir = Join-Path $ROOT $services[$port]
    Write-Step "port $port down - starting $($services[$port]) (no python process is killed)"
    $procSvc = Start-Process -FilePath "python" -ArgumentList "run.py" -WorkingDirectory $dir -PassThru -WindowStyle Hidden
    $startedProcs += $procSvc
    $up = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep 2
        $c = (curl.exe -s -o "NUL" -m 3 -w "%{http_code}" "http://127.0.0.1:$port" 2>$null)
        if ($c -match '^2\d\d$') { $up = $true; break }
    }
    if ($up) { Write-OK "$($services[$port]) up on $port (PID $($procSvc.Id))" }
    else { Write-Warn "$($services[$port]) did not answer on $port in time" }
}

# ============================================================
# 4. Start one natapp process per token
# ============================================================
Write-Step "Starting natapp tunnels..."

$tunnels = @()
foreach ($port in $tokens.Keys) {
    $outLog = "$LOG_DIR\natapp_${port}.log"
    Remove-Item $outLog -Force -ErrorAction SilentlyContinue
    # natapp v3 draws a console TUI. Redirecting its stdout with Start-Process leaves the
    # client stuck at "正在连接认证服务器进行登录" without ever opening a socket, so the
    # log has to go to a file through natapp's own -log switch.
    $proc = Start-Process -FilePath $exe `
        -ArgumentList "-authtoken=$($tokens[$port])", "-log=$outLog", "-loglevel=INFO" `
        -WorkingDirectory (Split-Path -Parent $exe) `
        -PassThru -WindowStyle Hidden
    $tunnels += [pscustomobject]@{ Port = $port; Proc = $proc; Url = $null; Local = $null; Log = $outLog }
    Write-Step "$($services[$port]) tunnel starting (PID $($proc.Id))"
}

# ============================================================
# 5. Collect public URLs from the [STAT] status line
# ============================================================
Write-Host ""
Write-Step "Waiting for Forwarding URLs..."

# natapp keeps the log file open for writing, so plain Get-Content can hit a sharing
# violation; open it with ReadWrite sharing instead.
function Read-TunnelLog($path) {
    if (-not (Test-Path $path)) { return @() }
    try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $sr = New-Object System.IO.StreamReader($fs)
        $text = $sr.ReadToEnd()
        $sr.Dispose(); $fs.Dispose()
        return @($text -split "`r?`n")
    } catch {
        return @()
    }
}

$dead = $false
$deadline = (Get-Date).AddSeconds(40)
while ((Get-Date) -lt $deadline) {
    $pending = @($tunnels | Where-Object { -not $_.Url })
    if ($pending.Count -eq 0) { break }
    foreach ($t in $pending) {
        foreach ($line in @(Read-TunnelLog $t.Log)) {
            if ($line -match 'forwarding=(https?://\S+)\s+local=(\S+)') { $t.Url = $Matches[1]; $t.Local = $Matches[2]; break }
            if (-not $t.Url -and $line -match 'Forwarding\s+(https?://\S+)') { $t.Url = $Matches[1]; break }
        }
        if (-not $t.Url -and -not (Get-Process -Id $t.Proc.Id -ErrorAction SilentlyContinue)) {
            Write-Warn "$($services[$t.Port]) natapp exited; last log lines:"
            Get-Content $t.Log -Tail 4 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
            $dead = $true
        }
    }
    if ($dead -and @($tunnels | Where-Object { -not $_.Url }).Count -eq $tunnels.Count) { break }
    Write-Host "  ." -NoNewline -ForegroundColor DarkGray
    Start-Sleep 2
}
Write-Host ""

# ============================================================
# 6. Prove the public URL actually serves the app
# ============================================================
foreach ($t in $tunnels) {
    if (-not $t.Url) { continue }
    $ok = $false; $code = ""
    for ($i = 1; $i -le 4; $i++) {
        $code = (curl.exe -s -o "NUL" -m 25 -w "%{http_code}" $t.Url 2>$null)
        if ($code -match '^2\d\d$') { $ok = $true; break }
        Start-Sleep 3
    }
    if ($ok) { Write-OK "public check passed: $($services[$t.Port]) -> $($t.Url)" }
    else { Write-Warn "public check failed (HTTP $code): $($t.Url)" }
}

# ============================================================
# 7. Results
# ============================================================
$live = @($tunnels | Where-Object { $_.Url })
Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
if ($live.Count -eq 0) {
    Write-Host "  No tunnel came up - logs: $LOG_DIR" -ForegroundColor Red
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host "  Check: the tunnel's 本地端口 in the natapp dashboard matches the port below," -ForegroundColor Yellow
    Write-Host "  the client shows 'online' in the dashboard, and the tunnel is not expired." -ForegroundColor Yellow
    foreach ($port in $tokens.Keys) { Write-Host "    port $port needs dashboard 本地端口 = $port" -ForegroundColor Gray }
    foreach ($t in $tunnels) { Stop-Process -Id $t.Proc.Id -Force -ErrorAction SilentlyContinue }
    Write-Host "  Local services were left running." -ForegroundColor Green
    pause; exit 1
}

Write-Host "  Public addresses:" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
foreach ($t in $live) {
    # $t.Local comes from natapp's own NewTunnel message, so it proves which local port
    # the dashboard has bound to this tunnel rather than just echoing our config.
    $localTxt = if ($t.Local) { $t.Local } else { "localhost:$($t.Port)" }
    Write-Host ("    {0,-8} : {1}  -> {2}" -f $services[$t.Port], $t.Url, $localTxt) -ForegroundColor Yellow
}
foreach ($t in @($tunnels | Where-Object { -not $_.Url })) {
    Write-Host ("    {0,-8} : unavailable" -f $services[$t.Port]) -ForegroundColor DarkGray
}
Write-Host ""
Write-Host "  Free tier: domain changes on restart, no HTTPS support." -ForegroundColor Gray
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  Press ESC to stop the tunnels (python services stay up)..." -ForegroundColor White
Write-Host "==========================================" -ForegroundColor Cyan

try {
    while ($true) {
        $key = [Console]::ReadKey($true)
        if ($key.Key -eq [ConsoleKey]::Escape) { break }
    }
} catch {
    Write-Warn "No interactive console available - tunnels keep running in the background."
    exit 0
}

Write-Host ""
Write-Step "Stopping tunnels..."
foreach ($t in $tunnels) { Stop-Process -Id $t.Proc.Id -Force -ErrorAction SilentlyContinue }
Get-Process -Name "natapp" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Write-OK "Tunnels stopped; 5000/5001 left running"
Start-Sleep 1

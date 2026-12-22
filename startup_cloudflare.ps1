# Cloudflare quick-tunnel startup - local services + trycloudflare.com HTTPS URLs
# Mirrors startup_natapp.ps1. It never kills python: services already listening are reused.
$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ROOT

$CONF = Join-Path $ROOT "cloudflare.conf"
$LOG_DIR = "$env:TEMP\cf_tunnels"
New-Item -ItemType Directory -Force -Path $LOG_DIR | Out-Null

function Write-Step($msg) { Write-Host "  $msg" -ForegroundColor Gray }
function Write-OK($msg)   { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "  [WARN] $msg" -ForegroundColor Yellow }
function Write-Err($msg)  { Write-Host "  [ERROR] $msg" -ForegroundColor Red }

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  BullySim - Public Launch (Cloudflare)" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""

# ============================================================
# 1. Read config (optional - defaults to port 5000 only)
# ============================================================
Write-Step "Reading cloudflare.conf..."

$cfg = @{}
if (Test-Path $CONF) {
    foreach ($line in @(Get-Content $CONF)) {
        if ($line -match '^\s*([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$') { $cfg[$Matches[1].ToUpper()] = $Matches[2] }
    }
    Write-OK "cloudflare.conf loaded"
} else {
    Write-Warn "cloudflare.conf not found - using defaults (5000 only)"
}

# Keys must be strings: an OrderedDictionary with int keys hits PowerShell's
# positional indexer and throws ArgumentOutOfRangeException instead of storing.
$services = [ordered]@{ '5000' = "fin_ver"; '5001' = "noreset" }
$enabled = [ordered]@{}
foreach ($port in $services.Keys) {
    $val = $cfg["ENABLE_$port"]
    if (-not $val) { $val = if ($port -eq '5000') { "1" } else { "" } }
    if ($val -match '^[1YyTt]') { $enabled[$port] = $services[$port] }
}
if ($enabled.Count -eq 0) {
    Write-Err "Nothing enabled: set ENABLE_5000=1 and/or ENABLE_5001=1 in cloudflare.conf"
    pause; exit 1
}
foreach ($port in $enabled.Keys) { Write-OK "port $port -> $($enabled[$port])" }

# ============================================================
# 2. Locate cloudflared.exe
# ============================================================
Write-Step "Locating cloudflared.exe..."

$candidates = @()
if ($cfg["CF_EXE"]) { $candidates += $cfg["CF_EXE"] }
$candidates += (Join-Path $ROOT "cloudflared\cloudflared.exe")
$candidates += (Join-Path $ROOT "cloudflared.exe")
$cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
if ($cmd) { $candidates += $cmd.Source }
$candidates += "C:\Program Files (x86)\cloudflared\cloudflared.exe"
$candidates += "C:\Program Files\cloudflared\cloudflared.exe"

$exe = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $exe) {
    Write-Err "cloudflared.exe not found"
    Write-Host "  Download from https://github.com/cloudflare/cloudflared/releases (windows-amd64)," -ForegroundColor Yellow
    Write-Host "  then put it in <project>\cloudflared\cloudflared.exe or set CF_EXE= in cloudflare.conf." -ForegroundColor Yellow
    pause; exit 1
}
$ver = (& $exe --version) 2>$null
Write-OK "cloudflared: $exe ($ver)"

# ============================================================
# 3. Make sure the local services answer - WITHOUT killing python
# ============================================================
Write-Step "Checking local services..."

foreach ($port in $enabled.Keys) {
    $code = (curl.exe -s -o "NUL" -m 4 -w "%{http_code}" "http://127.0.0.1:$port" 2>$null)
    if ($code -match '^2\d\d$') {
        Write-OK "port $port already serving ($($enabled[$port])), reusing it"
        continue
    }
    Write-Err "port $port is not answering - start $($enabled[$port]) first"
    Write-Host "    cd $(Join-Path $ROOT $enabled[$port]); python run.py" -ForegroundColor Yellow
    Write-Host "  This script will not stop or restart any python process." -ForegroundColor Gray
    pause; exit 1
}

# ============================================================
# 4. Start one cloudflared quick tunnel per port
# ============================================================
Write-Step "Starting Cloudflare quick tunnels..."

$tunnels = @()
foreach ($port in $enabled.Keys) {
    $outLog = "$LOG_DIR\cf_${port}_stdout.log"
    $errLog = "$LOG_DIR\cf_${port}_stderr.log"
    Remove-Item $outLog, $errLog -Force -ErrorAction SilentlyContinue
    # Quick tunnels are issued by the service on demand: no account, no login,
    # and the subdomain is random every time the process starts.
    $proc = Start-Process -FilePath $exe `
        -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$port" `
        -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $outLog -RedirectStandardError $errLog
    $tunnels += [pscustomobject]@{ Port = $port; Proc = $proc; Url = $null; Log = $outLog; ErrLog = $errLog }
    Write-Step "$($enabled[$port]) tunnel starting (PID $($proc.Id))"
    Start-Sleep 1
}

# ============================================================
# 5. Collect the public URLs
# ============================================================
Write-Host ""
Write-Step "Waiting for trycloudflare.com URLs..."

$deadline = (Get-Date).AddSeconds(90)
while ((Get-Date) -lt $deadline) {
    $pending = @($tunnels | Where-Object { -not $_.Url })
    if ($pending.Count -eq 0) { break }
    foreach ($t in $pending) {
        foreach ($logFile in @($t.ErrLog, $t.Log)) {
            if (-not (Test-Path $logFile)) { continue }
            foreach ($line in @(Get-Content $logFile -ErrorAction SilentlyContinue)) {
                # cloudflared also prints "https://api.trycloudflare.com/tunnel" inside
                # its failure banner, so the "api." host has to be excluded explicitly.
                if ($line -match '(https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com)') { $t.Url = $Matches[1]; break }
            }
            if ($t.Url) { break }
        }
        if (-not $t.Url -and -not (Get-Process -Id $t.Proc.Id -ErrorAction SilentlyContinue)) {
            Write-Warn "$($enabled[$t.Port]) cloudflared exited; last log lines:"
            Get-Content $t.ErrLog -Tail 4 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
        }
    }
    if (@($tunnels | Where-Object { Get-Process -Id $_.Proc.Id -ErrorAction SilentlyContinue }).Count -eq 0) { break }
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
        $code = (curl.exe -s -o "NUL" -m 30 -w "%{http_code}" $t.Url 2>$null)
        if ($code -match '^2\d\d$') { $ok = $true; break }
        Start-Sleep 3
    }
    if ($ok) { Write-OK "public check passed (HTTP $code): $($enabled[$t.Port]) -> $($t.Url)" }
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
    # Error 1015 is Cloudflare refusing to mint another quick tunnel for this IP.
    # Retrying immediately tends to extend the penalty, so say so instead of
    # pointing at the proxy, which is not the cause here.
    $rateLimited = @($tunnels | Where-Object {
        (Test-Path $_.ErrLog) -and (Select-String -Path $_.ErrLog -Pattern 'error code: 1015|429 Too Many Requests' -Quiet -ErrorAction SilentlyContinue)
    })
    if ($rateLimited.Count -gt 0) {
        Write-Warn "Cloudflare refused to issue a quick tunnel: rate limited (error 1015)."
        Write-Host "  Do not retry in a loop - each attempt can push the cooldown further." -ForegroundColor Yellow
        Write-Host "  Quick tunnels are account-less and Cloudflare documents them as" -ForegroundColor Yellow
        Write-Host "  experiment-only. A named tunnel (own domain, free Cloudflare plan) is" -ForegroundColor Yellow
        Write-Host "  not rate limited and keeps one fixed URL across restarts." -ForegroundColor Yellow
        Write-Host ""
    }
    if ($rateLimited.Count -eq 0) {
        Write-Host "  cloudflared reaches Cloudflare over HTTPS/QUIC directly and ignores the" -ForegroundColor Yellow
        Write-Host "  system proxy, so a Clash/Verge rule that blocks overseas traffic will" -ForegroundColor Yellow
        Write-Host "  make registration fail even when a browser opens Cloudflare fine." -ForegroundColor Yellow
        Write-Host "  Creating many quick tunnels in a row is rate-limited (HTTP 429); wait a" -ForegroundColor Yellow
        Write-Host "  few minutes before retrying." -ForegroundColor Yellow
    }
    foreach ($t in $tunnels) { Stop-Process -Id $t.Proc.Id -Force -ErrorAction SilentlyContinue }
    Write-Host "  Local services were left running." -ForegroundColor Green
    pause; exit 1
}

Write-Host "  Public addresses (HTTPS):" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
foreach ($t in $live) {
    Write-Host ("    {0,-8} : {1}" -f $enabled[$t.Port], $t.Url) -ForegroundColor Yellow
}
foreach ($t in @($tunnels | Where-Object { -not $_.Url })) {
    Write-Host ("    {0,-8} : unavailable" -f $enabled[$t.Port]) -ForegroundColor DarkGray
}
Write-Host ""
Write-Host "  Quick tunnel: the URL changes every restart, so announce it after this" -ForegroundColor Gray
Write-Host "  window opens. Closing the window stops the tunnel but keeps python up." -ForegroundColor Gray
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
Write-OK "Tunnels stopped; 5000/5001 left running"
Start-Sleep 1

# Public startup script - starts services + Cloudflare tunnels
$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ROOT

$TEMP_DIR = "$env:TEMP\bullysim_tunnels"
New-Item -ItemType Directory -Force -Path $TEMP_DIR | Out-Null

function Write-Step($msg) { Write-Host "  $msg" -ForegroundColor Gray }
function Write-OK($msg)   { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "  [WARN] $msg" -ForegroundColor Yellow }
function Write-Err($msg)  { Write-Host "  [ERROR] $msg" -ForegroundColor Red }

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  BullySim - Public Launch" -ForegroundColor Green
Write-Host "  (Cloudflare Tunnel)" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""

# ============================================================
# 1. Check environment
# ============================================================
Write-Step "Checking environment..."

$pythonOk = $true
try { python --version 2>&1 | Out-Null } catch { $pythonOk = $false }
if (-not $pythonOk) {
    Write-Err "Python not found. Please install Python 3.11+"
    pause; exit 1
}
Write-OK "Python ready"

$cfOk = $true
try { cloudflared version 2>&1 | Out-Null } catch { $cfOk = $false }
if (-not $cfOk) {
    Write-Err "cloudflared not found"
    Write-Host "  Install: winget install cloudflared" -ForegroundColor Yellow
    Write-Host "  Or download: https://github.com/cloudflare/cloudflared/releases" -ForegroundColor Yellow
    pause; exit 1
}
Write-OK "cloudflared ready"

# ============================================================
# 2. Check .env (API Key)
# ============================================================
Write-Step "Checking API Key..."

$finEnv = Join-Path $ROOT "fin_ver\.env"
$noresetEnv = Join-Path $ROOT "noreset\.env"

$envOk = $true
if (-not (Test-Path $finEnv)) {
    Write-Err "fin_ver\.env not found"
    $envOk = $false
}
if (-not (Test-Path $noresetEnv)) {
    Write-Err "noreset\.env not found"
    $envOk = $false
}
if (-not $envOk) {
    Write-Host "  Run startup.bat first to configure API Key" -ForegroundColor Yellow
    pause; exit 1
}

$finMatch = Select-String -Path $finEnv -Pattern 'DEEPSEEK_API_KEY=(\S+)'
$noresetMatch = Select-String -Path $noresetEnv -Pattern 'DEEPSEEK_API_KEY=(\S+)'
$finKey = if ($finMatch) { $finMatch.Matches.Groups[1].Value } else { $null }
$noresetKey = if ($noresetMatch) { $noresetMatch.Matches.Groups[1].Value } else { $null }

if ($finKey -and $finKey -ne 'your_deepseek_api_key_here') {
    Write-OK "fin_ver API Key: $($finKey.Substring(0, [Math]::Min(4, $finKey.Length)))***"
} else {
    Write-Err "fin_ver API Key not configured"
    pause; exit 1
}
if ($noresetKey -and $noresetKey -ne 'your_deepseek_api_key_here') {
    Write-OK "noreset API Key: $($noresetKey.Substring(0, [Math]::Min(4, $noresetKey.Length)))***"
} else {
    Write-Warn "noreset API Key not configured"
}

# ============================================================
# 2.5 Direct route precheck (BEFORE anything is stopped or started)
# cloudflared 2026.7.1 dials api.trycloudflare.com on its own and ignores
# HTTPS_PROXY / the system proxy: pointing HTTPS_PROXY at a closed port gives
# "context deadline exceeded", not "proxyconnect: connection refused".
# So a quick tunnel only works while a *direct* route to Cloudflare is up.
# ============================================================
Write-Step "Checking direct route to Cloudflare..."

# Probe the edge, not /tunnel: hitting the tunnel endpoint on every launch
# burns the account-less quick-tunnel quota (observed HTTP 429).
$directCode = (curl.exe -s -o "NUL" -m 12 -w "%{http_code}" "https://api.cloudflare.com/client/v4/branches" 2>$null)
if ($directCode -match '^\d{3}$' -and [int]$directCode -lt 500) {
    Write-OK "Direct route to Cloudflare is up (HTTP $directCode)"
} else {
    Write-Err "Direct route to Cloudflare is down (probe HTTP '$directCode') - skipping tunnel attempts"
    $ie = Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" -ErrorAction SilentlyContinue
    if ($ie -and $ie.ProxyEnable -eq 1 -and $ie.ProxyServer) {
        Write-Host "  Your system proxy ($($ie.ProxyServer)) may well reach Cloudflare, but cloudflared" -ForegroundColor Yellow
        Write-Host "  will not use it. Enable TUN mode (virtual NIC) in that client, or wait for the" -ForegroundColor Yellow
        Write-Host "  direct route to come back, then rerun." -ForegroundColor Yellow
    } else {
        Write-Host "  No system proxy is set. Quick tunnels need a direct route to Cloudflare." -ForegroundColor Yellow
    }
    Write-Host "  No service was stopped or started by this run." -ForegroundColor Green
    Write-Host ""
    pause
    exit 1
}

# ============================================================
# 3. Kill old processes
# ============================================================
Write-Step "Stopping old instances..."
Get-Process -Name "python" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-Process -Name "cloudflared" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep 2
Write-OK "Old processes cleaned"

# ============================================================
# 4. Start local services
# ============================================================
Write-Step "Starting local services..."

$procFin = Start-Process -FilePath "python" -ArgumentList "run.py" -WorkingDirectory (Join-Path $ROOT "fin_ver") -PassThru -WindowStyle Hidden
Write-OK "fin_ver started (PID $($procFin.Id))"

Start-Sleep 3

$procNo = Start-Process -FilePath "python" -ArgumentList "run.py" -WorkingDirectory (Join-Path $ROOT "noreset") -PassThru -WindowStyle Hidden
Write-OK "noreset started (PID $($procNo.Id))"

Write-Step "Waiting for services..."
$ready = $false
for ($i = 0; $i -lt 15; $i++) {
    try {
        $r5000 = Invoke-WebRequest -Uri "http://127.0.0.1:5000" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        $r5001 = Invoke-WebRequest -Uri "http://127.0.0.1:5001" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        $ready = $true
        break
    } catch {}
    Start-Sleep 2
}
if (-not $ready) {
    Write-Err "Local services timed out"
    Stop-Process -Id $procFin.Id -Force -ErrorAction SilentlyContinue
    Stop-Process -Id $procNo.Id -Force -ErrorAction SilentlyContinue
    pause; exit 1
}
Write-OK "Local services ready"

# ============================================================
# 5. Start Cloudflare tunnels
# ============================================================
Write-Step "Starting Cloudflare tunnels..."

Remove-Item "$TEMP_DIR\cloudflared_*" -Force -ErrorAction SilentlyContinue

# A real quick-tunnel URL is a random subdomain; cloudflared also prints
# "https://api.trycloudflare.com/tunnel" inside its failure message, so exclude "api.".
function Get-TunnelURL($stdoutLog, $stderrLog, $procId, $timeoutSec = 60) {
    $start = Get-Date
    while (((Get-Date) - $start).TotalSeconds -lt $timeoutSec) {
        foreach ($log in @($stdoutLog, $stderrLog)) {
            if (-not (Test-Path $log)) { continue }
            foreach ($line in @(Get-Content $log -ErrorAction SilentlyContinue)) {
                if ($line -match '(https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com)') {
                    return @{ Url = $Matches[1]; Error = $null }
                }
                if ($line -match 'failed to request quick Tunnel|hard_fail=true|failed to run the tunnel') {
                    return @{ Url = $null; Error = ($line.Trim() -replace '^\S+Z\s+(ERR|WRN|INF)\s*', '') }
                }
            }
        }
        if ($procId -and -not (Get-Process -Id $procId -ErrorAction SilentlyContinue)) {
            return @{ Url = $null; Error = "cloudflared exited before issuing a URL" }
        }
        Write-Host "  ." -NoNewline -ForegroundColor DarkGray
        Start-Sleep 2
    }
    return @{ Url = $null; Error = "timed out after $timeoutSec s" }
}

function Start-PublicTunnel($label, $port, $maxAttempts = 2) {
    $outLog = "$TEMP_DIR\cloudflared_${port}_stdout.log"
    $errLog = "$TEMP_DIR\cloudflared_${port}_stderr.log"
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        if ($attempt -gt 1) {
            Write-Warn "$label tunnel retry ($attempt/$maxAttempts)"
            # Quick-tunnel registration is rate limited per IP; back off.
            Start-Sleep 15
        }
        $proc = Start-Process -FilePath "cloudflared" `
            -ArgumentList "tunnel", "--url", "http://localhost:$port", "--protocol", "http2", "--no-prechecks" `
            -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput $outLog `
            -RedirectStandardError $errLog
        Write-Step "$label tunnel starting (PID $($proc.Id), attempt $attempt/$maxAttempts)"
        $r = Get-TunnelURL $outLog $errLog $proc.Id
        if ($r.Url) {
            Write-OK "$label public URL: $($r.Url)"
            return @{ Proc = $proc; Url = $r.Url }
        }
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        Write-Warn "$label attempt $attempt failed: $($r.Error)"
        # Keep the failing log for post-mortem instead of deleting it.
        foreach ($log in @($outLog, $errLog)) {
            if (Test-Path $log) {
                Move-Item $log ($log -replace '\.log$', "_a${attempt}.log") -Force -ErrorAction SilentlyContinue
            }
        }    }
    return @{ Proc = $null; Url = $null }
}

$t5000 = Start-PublicTunnel "fin_ver" 5000
$t5001 = Start-PublicTunnel "noreset" 5001
$procCf5000 = $t5000.Proc
$procCf5001 = $t5001.Proc
$url5000 = $t5000.Url
$url5001 = $t5001.Url

# ============================================================
# 7. Display results
# ============================================================
Write-Host ""
Write-Host ""

if (-not $url5000 -and -not $url5001) {
    Write-Err "No public URL was obtained. Local services keep running."
    Write-Host "  cloudflared could not register a quick tunnel. The exact error is in:" -ForegroundColor Yellow
    Write-Host "    $TEMP_DIR\cloudflared_5000_a2.log / cloudflared_5001_a2.log" -ForegroundColor Gray
    Write-Host "  Direct access to Cloudflare is intermittent on this network and cloudflared cannot" -ForegroundColor Yellow
    Write-Host "  use a system proxy - enable TUN mode in your proxy client, or rerun later." -ForegroundColor Yellow
    Write-Host "  Note: https://api.trycloudflare.com/tunnel is the registration endpoint, NOT a public URL." -ForegroundColor Yellow
    Write-Host ""
    pause
    exit 1
}

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  All services started" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Local addresses:" -ForegroundColor White
Write-Host "    fin_ver  : http://localhost:5000" -ForegroundColor Gray
Write-Host "    noreset  : http://localhost:5001" -ForegroundColor Gray
Write-Host ""

if ($url5000) {
    Write-Host "  Public addresses:" -ForegroundColor White
    Write-Host "    fin_ver  : $url5000" -ForegroundColor Yellow
} else {
    Write-Warn "fin_ver public URL unavailable (local only)"
}

if ($url5001) {
    Write-Host "    noreset  : $url5001" -ForegroundColor Yellow
} else {
    Write-Warn "noreset public URL unavailable (local only)"
}

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  Press ESC to stop all services..." -ForegroundColor White
Write-Host "==========================================" -ForegroundColor Cyan

while ($true) {
    $key = [Console]::ReadKey($true)
    if ($key.Key -eq [ConsoleKey]::Escape) { break }
}

# ============================================================
# 8. Cleanup
# ============================================================
Write-Host ""
Write-Step "Stopping services..."

foreach ($p in @($procCf5000, $procCf5001, $procFin, $procNo)) {
    if ($p) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
}

Get-Process -Name "python" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-Process -Name "cloudflared" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

Write-OK "All services stopped"
Start-Sleep 1

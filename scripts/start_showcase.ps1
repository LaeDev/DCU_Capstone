# 듀얼 모니터 부스 쇼케이스 실행 스크립트 (Monitor 1 = terminal.html, Monitor 2 = stage.html).
param(
    [int]$StageX = 2560, [int]$StageY = 0, [int]$StageW = 1920, [int]$StageH = 1080,
    [int]$TermX  = 0,    [int]$TermY  = 0, [int]$TermW  = 2048, [int]$TermH  = 1280,
    [int]$Port   = 8000,
    [string]$EnvRoot = "",
    [string]$PythonExe = "",
    [switch]$Windowed
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Root = if ($EnvRoot) {
    $EnvRoot
} elseif ($env:CORE_ENV_ROOT) {
    $env:CORE_ENV_ROOT
} else {
    $Repo
}

$EnvScript = Join-Path $Root "env.ps1"
if (Test-Path $EnvScript) {
    . $EnvScript
}

$OllamaHost = if ($env:OLLAMA_URL) { $env:OLLAMA_URL.TrimEnd("/") } else { "http://127.0.0.1:11434" }
$LogDir = if ($env:CORE_LOG_DIR) { $env:CORE_LOG_DIR } else { Join-Path $Root "logs" }
$CacheDir = if ($env:CORE_CACHE_DIR) { $env:CORE_CACHE_DIR } else { Join-Path $Root "cache" }
New-Item -ItemType Directory -Force -Path $LogDir, $CacheDir | Out-Null

function Resolve-Python {
    param([string]$Explicit)
    if ($Explicit -and (Test-Path $Explicit)) { return $Explicit }
    $candidates = @(
        (Join-Path $Repo ".venv\Scripts\python.exe"),
        (Join-Path $Repo "venv\Scripts\python.exe"),
        (Join-Path $Root "venv\Scripts\python.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "Python executable not found. Pass -PythonExe or activate a virtual environment."
}

function Test-Http($url) {
    try { $null = Invoke-RestMethod -Uri $url -TimeoutSec 2; return $true } catch { return $false }
}

if (-not (Test-Http "$OllamaHost/api/tags")) {
    Write-Host "[1/3] Starting Ollama..." -ForegroundColor Cyan
    $OllamaStarter = Join-Path $Root "start_ollama.ps1"
    if (Test-Path $OllamaStarter) {
        & $OllamaStarter
    } else {
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    }
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Http "$OllamaHost/api/tags") { break }
    }
} else {
    Write-Host "[1/3] Ollama OK ($OllamaHost)" -ForegroundColor Green
}

$ServerUrl = "http://127.0.0.1:$Port"
if (-not (Test-Http "$ServerUrl/api/demo/status")) {
    Write-Host "[2/3] Starting CORE server on $ServerUrl ..." -ForegroundColor Cyan
    $Py = Resolve-Python -Explicit $PythonExe
    Start-Process -FilePath $Py -ArgumentList "-m", "uvicorn", "core.server:app", "--host", "127.0.0.1", "--port", "$Port" `
        -WorkingDirectory $Repo -RedirectStandardOutput (Join-Path $LogDir "showcase_server.log") `
        -RedirectStandardError (Join-Path $LogDir "showcase_server.err.log") -WindowStyle Hidden
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 750
        if (Test-Http "$ServerUrl/api/demo/status") { $ready = $true; break }
    }
    if (-not $ready) {
        throw "CORE server failed to start. Check logs under $LogDir"
    }
} else {
    Write-Host "[2/3] CORE server OK ($ServerUrl)" -ForegroundColor Green
}

$BrowserCandidates = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LocalAppData\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
)
$Browser = $BrowserCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Browser) {
    throw "Chrome/Edge executable not found."
}

$ProfileStage = Join-Path $CacheDir "chrome_showcase_stage"
$ProfileTerm  = Join-Path $CacheDir "chrome_showcase_terminal"
New-Item -ItemType Directory -Force -Path $ProfileStage, $ProfileTerm | Out-Null

# Alt+F4 등으로 키오스크 창을 닫은 뒤 재실행할 때 '페이지 복구' 말풍선이 뜨지 않게 프로필 상태를 정리한다.
function Clear-ChromeCrashState($ProfileDir) {
    $def = Join-Path $ProfileDir "Default"
    $sess = Join-Path $def "Sessions"
    if (Test-Path $sess) { Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $sess }
    $pref = Join-Path $def "Preferences"
    if (Test-Path $pref) {
        try {
            $txt = Get-Content -Raw -Encoding UTF8 $pref
            $txt = $txt -replace '"exit_type"\s*:\s*"Crashed"', '"exit_type":"Normal"'
            $txt = $txt -replace '"exited_cleanly"\s*:\s*false', '"exited_cleanly":true'
            Set-Content -Path $pref -Value $txt -Encoding UTF8 -NoNewline
        } catch {}
    }
}

$CommonFlags = @(
    "--new-window",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-session-crashed-bubble",
    "--hide-crash-restore-bubble",
    "--disable-features=Translate",
    "--noerrdialogs",
    "--disable-infobars",
    "--autoplay-policy=no-user-gesture-required"
)

function Open-MonitorWindow($ProfileDir, $X, $Y, $W, $H, $Url) {
    Clear-ChromeCrashState $ProfileDir
    $args = @("--user-data-dir=$ProfileDir", "--window-position=$X,$Y", "--window-size=$W,$H") + $CommonFlags
    if ($Windowed) {
        $args += "--app=$Url"
    } else {
        $args += @("--kiosk", $Url)
    }
    Start-Process -FilePath $Browser -ArgumentList $args
}

Write-Host "[3/3] Launching Dual-Monitor Showcase..." -ForegroundColor Cyan
Write-Host "  Monitor 1 (Terminal): $ServerUrl/demo/terminal.html  @ ($TermX,$TermY) ${TermW}x${TermH}"
Write-Host "  Monitor 2 (Stage)   : $ServerUrl/demo/stage.html     @ ($StageX,$StageY) ${StageW}x${StageH}"

Open-MonitorWindow $ProfileTerm  $TermX  $TermY  $TermW  $TermH  "$ServerUrl/demo/terminal.html"
Start-Sleep -Milliseconds 1200
Open-MonitorWindow $ProfileStage $StageX $StageY $StageW $StageH "$ServerUrl/demo/stage.html"

Write-Host "Done! (종료: 각 창에서 Alt+F4)" -ForegroundColor Green

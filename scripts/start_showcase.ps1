<#
.SYNOPSIS
  CORE 듀얼 모니터 쇼케이스 실행 스크립트 (Monitor 2 = stage.html, Monitor 1 = terminal.html)
.DESCRIPTION
  1) 선택적 env.ps1(CORE_ENV_ROOT 또는 저장소 상위 폴더)이 있으면 적용
  2) Ollama 서버(OLLAMA_URL, 기본 127.0.0.1:11434) 및 CORE 통합 서버(uvicorn core.server:app) 확인 및 기동
  3) Chrome 또는 Edge 2개 창을 각각 외부/노트북 모니터 좌표에 --kiosk(또는 -Windowed)로 실행
#>
param(
    [int]$StageX = 2560, [int]$StageY = 0, [int]$StageW = 1920, [int]$StageH = 1080,
    [int]$TermX  = 0,    [int]$TermY  = 0, [int]$TermW  = 2048, [int]$TermH  = 1280,
    [int]$Port   = 8000,
    [string]$EnvRoot = "",
    [string]$PythonExe = "",
    [switch]$Windowed   # 테스트 시 전체화면(--kiosk) 대신 일반 앱 창으로 열기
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

# 1. Ollama 확인 및 기동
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

# 2. CORE 서버(uvicorn core.server:app) 확인 및 기동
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

# 3. Chrome 또는 Edge 찾기 및 듀얼 모니터 창 2개 실행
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

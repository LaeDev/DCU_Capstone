<#
.SYNOPSIS
  CORE 듀얼 모니터 쇼케이스 실행 스크립트 (Monitor 2 = stage.html, Monitor 1 = terminal.html)
.DESCRIPTION
  1) env.ps1 적용 (모든 캐시·모델·로그를 C:\Users\LaeDev\Desktop\DCUCapstone 안에 격리)
  2) Ollama 서버(127.0.0.1:11434) 및 liff_server(127.0.0.1:8000) 확인·기동
  3) Chrome 2개 창을 각각 외부/노트북 모니터 좌표에 --kiosk 로 실행
#>
param(
    # ---- 모니터 좌표 한 줄 설정 (외부 DISPLAY5 = 메인 stage, 노트북 DISPLAY1 = 터미널) ----
    [int]$StageX = 2560, [int]$StageY = 0, [int]$StageW = 1920, [int]$StageH = 1080,
    [int]$TermX  = 0,    [int]$TermY  = 0, [int]$TermW  = 2048, [int]$TermH  = 1280,
    [int]$Port   = 8000,
    [switch]$Windowed   # 테스트 시 전체화면(--kiosk) 대신 일반 앱 창으로 열기
)

$ErrorActionPreference = "Stop"
$Root = "C:\Users\LaeDev\Desktop\DCUCapstone"
$Repo = Join-Path $Root "DCU_Capstone"
. (Join-Path $Root "env.ps1")

# 1. Ollama 확인 및 기동
function Test-Http($url) {
    try { $null = Invoke-RestMethod -Uri $url -TimeoutSec 2; return $true } catch { return $false }
}

if (-not (Test-Http "http://127.0.0.1:11434/api/tags")) {
    Write-Host "[1/3] Starting Ollama..." -ForegroundColor Cyan
    & (Join-Path $Root "start_ollama.ps1")
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Http "http://127.0.0.1:11434/api/tags") { break }
    }
} else {
    Write-Host "[1/3] Ollama OK (http://127.0.0.1:11434)" -ForegroundColor Green
}

# 2. liff_server 확인 및 기동 (start_poc_server.ps1 -ServerOnly 재사용)
$ServerUrl = "http://127.0.0.1:$Port"
if (-not (Test-Http "$ServerUrl/api/demo/status")) {
    Write-Host "[2/3] Starting liff_server on $ServerUrl ..." -ForegroundColor Cyan
    $PocStarter = Join-Path $Root "start_poc_server.ps1"
    if ($Port -eq 8000 -and (Test-Path $PocStarter)) {
        & $PocStarter -ServerOnly
    } else {
        $LogDir = Join-Path $Root "logs"
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        $Py = Join-Path $Root "venv\Scripts\python.exe"
        Start-Process -FilePath $Py -ArgumentList "-m", "uvicorn", "liff_server:app", "--host", "127.0.0.1", "--port", "$Port" `
            -WorkingDirectory $Repo -RedirectStandardOutput (Join-Path $LogDir "showcase_server.log") `
            -RedirectStandardError (Join-Path $LogDir "showcase_server.err.log") -WindowStyle Hidden
    }
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 750
        if (Test-Http "$ServerUrl/api/demo/status") { $ready = $true; break }
    }
    if (-not $ready) {
        throw "liff_server failed to start. Check logs under $Root\logs"
    }
} else {
    Write-Host "[2/3] liff_server OK ($ServerUrl)" -ForegroundColor Green
}

# 3. Chrome(또는 Edge) 찾기 & 듀얼 모니터 창 2개 실행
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

$ProfileStage = Join-Path $Root "cache\chrome_showcase_stage"
$ProfileTerm  = Join-Path $Root "cache\chrome_showcase_terminal"
New-Item -ItemType Directory -Force -Path $ProfileStage, $ProfileTerm | Out-Null

# 이전 비정상 종료(Alt+F4 등) 시 남는 '페이지 복구' 말풍선·세션 탭 복원 방지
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

param([string]$PythonPath,[string]$ProviderFile,[switch]$NoBrowser,[switch]$Offline,[switch]$Restart,[ValidateSet('Development','Studio','Evaluation','Chat')][string]$Profile='Studio')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
$logs = Join-Path $root 'run-logs'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
if ($PythonPath) { $python = (Resolve-Path -LiteralPath $PythonPath).Path }
if ($ProviderFile) { $env:AU_PROVIDER_FILE = (Resolve-Path -LiteralPath $ProviderFile).Path }
$env:PYTHONUTF8 = '1'
$env:FASTEMBED_CACHE_PATH = Join-Path $root 'data\models'
$env:HF_HUB_OFFLINE = '1'
$env:AU_TRACE_EXPORT = 'langfuse'
$env:AU_TRACE_MODE = 'development'
$env:AU_BACKEND_TARGET = 'http://127.0.0.1:8003'
$env:LANGCHAIN_TRACING = 'false'
$env:LANGCHAIN_TRACING_V2 = 'false'
$env:LANGSMITH_TRACING = 'false'
$api = 'http://127.0.0.1:8003'
$portal = 'http://127.0.0.1:5175'
$qdrant = 'http://127.0.0.1:6339'
function Test-AuPage([string]$url, [string]$pattern) {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 4
        return $resp.Content -match $pattern
    } catch { return $false }
}
function Wait-AuPage([string]$url, [string]$pattern, $process) {
    for ($i = 0; $i -lt 150; $i++) {
        if (Test-AuPage $url $pattern) { return }
        if ($process -and $process.HasExited) { break }
        Start-Sleep -Seconds 1
    }
    throw "Could not load $url. See $logs"
}
$runningEngine = $false
try {
    docker.exe info --format '{{.ServerVersion}}' 2>$null | Out-Null
    $runningEngine = $LASTEXITCODE -eq 0
} catch { $runningEngine = $false }
if (!$runningEngine) {
    Write-Host 'Starting Docker Desktop...'
    docker.exe desktop start --timeout 180
    if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop and retry.' }
}
if ($Profile -eq 'Chat') {
    $env:AU_TRACE_EXPORT = 'off'
    $env:AU_TRACE_EXCERPTS = 'false'
} else {
$services = @('compose','--env-file','.env.observability','-f','compose.lab.yaml')
if ($Profile -eq 'Studio') { $services += @('--profile','studio') }
docker.exe @services up -d
if ($LASTEXITCODE -ne 0) { throw 'Could not start the private observability stack.' }
Wait-AuPage 'http://127.0.0.1:3000/api/public/health' 'OK' $null
if ($Profile -eq 'Studio') {
    Wait-AuPage 'http://127.0.0.1:7860/health' '.' $null
    & $python -B local_tools\install_flow.py
    if ($LASTEXITCODE -ne 0) { throw 'Langflow could not load the V3 workflow.' }
}
}
$running = docker.exe inspect -f '{{.State.Running}}' au-sahayak-qdrant-v3
if ($LASTEXITCODE -ne 0) { throw 'Local Qdrant container missing.' }
if ($running -ne 'true') {
    docker.exe start au-sahayak-qdrant-v3
    if ($LASTEXITCODE -ne 0) { throw 'Could not start Qdrant.' }
}
Wait-AuPage "$qdrant/collections" 'collections' $null
$collection = (Invoke-RestMethod "$qdrant/collections/au_bank_rag_v3").result
if ($collection.points_count -lt 1 -or !(Test-Path 'data\indexes\v2_cpu\parent_chunks.db')) {
    Write-Host 'The first index is not ready. Latest progress:'
    Get-Content "$logs\index.log" -Tail 2
    throw 'Wait for indexing to finish. If interrupted, see RUNNER.md.'
}
Write-Host "V3 index has $($collection.points_count) points."
if ($Profile -eq 'Evaluation') { Write-Host 'Evaluation services ready. No providers enabled.'; return }
if (!$Offline -and !$ProviderFile -and !(Test-Path -LiteralPath (Join-Path $root '.env') -PathType Leaf)) {
    throw 'Could not find the V3 .env for DeepSeek. No preview was substituted.'
}
# Never reuse a stale offline server when a live chat was requested.
if (Test-AuPage "$api/inspect" 'Retrieval inspector') {
    $oldMode = $null
    try { $oldMode = (Invoke-RestMethod -Uri "$api/health" -TimeoutSec 5).read_only_preview } catch {}
    if ($Restart -or $null -eq $oldMode -or $oldMode -ne [bool]$Offline) {
        $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8003 -State Listen -ErrorAction Stop
        $worker = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
        if ($worker.Name -ne 'python.exe' -or !$worker.CommandLine.Contains($python) -or
            !$worker.CommandLine.Contains('local_tools\serve.py')) {
            throw 'Port 8003 is owned by an unrecognized process. Close that server before launching V3.'
        }
        Write-Host 'Switching the V3 website backend...'
        Stop-Process -Id $worker.ProcessId -ErrorAction Stop
        Wait-Process -Id $worker.ProcessId -Timeout 15 -ErrorAction SilentlyContinue
    }
}
if (!(Test-AuPage "$api/inspect" 'Retrieval inspector')) {
    if (Test-AuPage "$api/health/live" '.') { throw 'Port 8003 is in use by another server.' }
    Write-Host 'Starting the V3 backend and loading retrieval models...'
    $serverArgs = @('-B','-u','local_tools\serve.py')
    if ($Offline) { $serverArgs += '--offline' }
    $server = Start-Process -FilePath $python -WorkingDirectory $root -WindowStyle Hidden -PassThru `
        -ArgumentList $serverArgs `
        -RedirectStandardOutput "$logs\backend.out.log" -RedirectStandardError "$logs\backend.err.log"
    Wait-AuPage "$api/inspect" 'Retrieval inspector' $server
}
try { $health = Invoke-RestMethod -Uri "$api/health" -TimeoutSec 8 }
catch { throw "V3 is unavailable. Check $logs\backend.err.log and the provider settings." }
if ($Offline) {
    if (!$health.read_only_preview -or $health.llm_configured) { throw 'The backend is not in preview mode.' }
} elseif ($health.read_only_preview -or !$health.llm_configured -or
          $health.llm_provider -ne 'deepseek' -or $health.llm_route -eq 'local') {
    throw 'DeepSeek is not configured for this backend. No offline substitution was made.'
}
# Speech is optional. A missing worker must never prevent text chat.
$voicePython = Join-Path $root 'voice\.venv\Scripts\python.exe'
if ((Test-Path $voicePython) -and !(Test-AuPage 'http://127.0.0.1:8014/voice/health' 'kalam-base-int8')) {
    try {
        Start-Process -FilePath $voicePython -WorkingDirectory $root -WindowStyle Hidden -ArgumentList '-B','-m','uvicorn','voice.server:app','--host','127.0.0.1','--port','8014','--workers','1','--ws-max-size','65536','--limit-concurrency','12','--no-access-log' -RedirectStandardOutput "$logs\voice.out.log" -RedirectStandardError "$logs\voice.err.log"
    } catch { Write-Warning 'Voice unavailable. Text chat is still available.' }
}
if (!(Test-AuPage "$portal/" 'AU Sahayak|/src/main.tsx')) {
    $node = (Get-Command node.exe).Source
    $vite = Start-Process -FilePath $node -WorkingDirectory "$root\frontend" -WindowStyle Hidden -PassThru `
        -ArgumentList '--preserve-symlinks','--preserve-symlinks-main','./node_modules/vite/bin/vite.js','--configLoader','native' `
        -RedirectStandardOutput "$logs\frontend.out.log" -RedirectStandardError "$logs\frontend.err.log"
    Wait-AuPage "$portal/" 'AU Sahayak|/src/main.tsx' $vite
}
Write-Host "AU Sahayak V3      $portal/"
if ($Profile -ne "Chat") { Write-Host "Langfuse           http://127.0.0.1:3000/project/au-v3" }
if ($Profile -eq 'Studio') {
    $flowId = (Get-Content "$logs\flow-id.txt" -Raw).Trim()
    Write-Host "Langflow           http://127.0.0.1:7860/flow/$flowId"
}
if ($Offline) {
    Write-Host 'Offline preview. No paid providers.'
} else {
    Write-Host "Live website chat configured. DeepSeek route: $($health.llm_route). Questions can incur provider charges."
}
Write-Host 'Local sign-in details are in .env.observability. Keep this file private.'
if (!$NoBrowser) { Start-Process "$portal/" }

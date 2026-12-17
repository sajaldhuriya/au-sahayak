param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$python = Join-Path $backend '.venv\Scripts\python.exe'
$backendUrl = 'http://127.0.0.1:8001'
$frontendUrl = 'http://localhost:5173'
$useV2 = (Test-Path -LiteralPath (Join-Path $root '.env')) -and (Select-String -LiteralPath (Join-Path $root '.env') -Pattern '^INDEX_VERSION=v2\s*$' -Quiet)
$collectionName = if ($useV2) { 'au_bank_rag_v2' } else { 'au_bank_rag' }
$qdrantBase = if ($useV2) { 'http://127.0.0.1:6337' } else { 'http://127.0.0.1:6333' }
$collectionUrl = "$qdrantBase/collections/$collectionName"
if ($useV2 -and -not (Test-Path -LiteralPath (Join-Path $root 'data/indexes/v2_cpu/parent_chunks.db'))) {
    throw 'V2 parent documents unavailable. Refusing to substitute the V1 index.'
}
$logs = Join-Path $root 'run-logs'

function Get-LocalJson([string]$url) {
    try { Invoke-RestMethod -Uri $url -TimeoutSec 3 } catch { $null }
}

function Wait-ForService([string]$name, [scriptblock]$ready, [int]$seconds = 90) {
    $deadline = [DateTime]::UtcNow.AddSeconds($seconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        if (& $ready) { return }
        Start-Sleep -Seconds 1
    }
    throw "$name did not become ready. Check $logs."
}

Get-Command docker.exe, node.exe, npm.cmd -ErrorAction Stop | Out-Null
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Backend Python was not found at $python."
}
New-Item -ItemType Directory -Path $logs -Force | Out-Null

$collection = Get-LocalJson $collectionUrl
if (-not $collection) {
    $qdrant = Get-LocalJson "$qdrantBase/"
    if ($qdrant) { throw "Qdrant is already running but $collectionName is unavailable." }
    if ($useV2) {
        docker.exe start au-sahayak-qdrant-v2
    } else {
        docker.exe compose -f (Join-Path $root 'docker-compose.yml') start qdrant
    }
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not start the existing Qdrant container. Start Docker Desktop and check the container.'
    }
    Wait-ForService 'Qdrant' { Get-LocalJson $collectionUrl }
    $collection = Get-LocalJson $collectionUrl
}
if (-not $collection -or $collection.result.points_count -lt 1) { throw "The $collectionName collection is empty or unavailable." }
Write-Host "Qdrant $collectionName has $($collection.result.points_count) points."

$health = Get-LocalJson "$backendUrl/health"
if (-not $health -and (Get-LocalJson "$backendUrl/health/live")) {
    throw 'The API is running but not ready. Inspect /health before restarting.'
}
if (-not $health) {
    Start-Process -FilePath $python -WorkingDirectory $backend -WindowStyle Hidden `
        -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8001','--no-proxy-headers' `
        -RedirectStandardOutput (Join-Path $logs 'backend.out.log') `
        -RedirectStandardError (Join-Path $logs 'backend.err.log')
} elseif ($health.collection -ne $collectionName) {
    throw 'A different application is using port 8001.'
}
Wait-ForService 'FastAPI' {
    $apiHealth = Get-LocalJson "$backendUrl/health"
    $apiHealth.qdrant_available -and $apiHealth.collection -eq $collectionName
}

Push-Location $frontend
try {
    if (-not (Test-Path 'node_modules/vite/bin/vite.js') -or -not (Test-Path 'node_modules/.bin/tsc.cmd')) {
        npm.cmd ci
        if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
    }
    if (-not (Get-LocalJson "$frontendUrl/health")) {
        $node = (Get-Command node.exe).Source
        $vite = Start-Process -FilePath $node -WorkingDirectory $frontend -WindowStyle Hidden -PassThru `
            -ArgumentList '--preserve-symlinks','--preserve-symlinks-main','./node_modules/vite/bin/vite.js','--configLoader','native' `
            -RedirectStandardOutput (Join-Path $logs 'frontend.out.log') `
            -RedirectStandardError (Join-Path $logs 'frontend.err.log')
        for ($attempt = 0; $attempt -lt 12; $attempt++) {
            if ($vite.HasExited -or (Get-LocalJson "$frontendUrl/health")) { break }
            Start-Sleep -Seconds 1
        }
        $vite.Refresh()
        if ($vite.HasExited -and -not (Get-LocalJson "$frontendUrl/health")) {
            Write-Host 'Vite development mode exited. Building and serving the production preview.'
            & $node --preserve-symlinks --preserve-symlinks-main ./node_modules/vite/bin/vite.js build --configLoader native
            if ($LASTEXITCODE -ne 0) { throw 'The frontend preview build failed.' }
            Start-Process -FilePath $node -WorkingDirectory $frontend -WindowStyle Hidden `
                -ArgumentList '--preserve-symlinks','--preserve-symlinks-main','./node_modules/vite/bin/vite.js','preview','--configLoader','native' `
                -RedirectStandardOutput (Join-Path $logs 'frontend-preview.out.log') `
                -RedirectStandardError (Join-Path $logs 'frontend-preview.err.log')
        }
    }
    Wait-ForService 'Vite' { (Get-LocalJson "$frontendUrl/health").qdrant_available }
} finally {
    Pop-Location
}

Write-Host "Portal: $frontendUrl"
Write-Host "API: $backendUrl/docs"
if (-not $NoBrowser) { Start-Process $frontendUrl }

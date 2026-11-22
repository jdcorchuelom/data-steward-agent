# Smoke local extremo a extremo, todo en modo fake (sin Claude, AWS, Neon, Qdrant ni LangSmith):
#   mcp_server (BACKEND_MODE=fake, :8000)  <-HTTP-  agent_api (LLM_MODE=fake, MCP real por HTTP, :8080)  <-  chat_web (:8081)
# Luego ejecuta scripts/smoke_local.py y detiene los procesos. Uso:  powershell -File scripts\smoke_local.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Logs = Join-Path ([IO.Path]::GetTempPath()) "steward-smoke"
New-Item -ItemType Directory -Force $Logs | Out-Null
$procs = @()

function Stop-Tree($p) { if ($p -and -not $p.HasExited) { & taskkill /T /F /PID $p.Id 2>$null | Out-Null } }

function Start-Svc($name, $python, $argList, $workdir, $envs) {
    $saved = @{}
    foreach ($k in $envs.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k, "Process"); [Environment]::SetEnvironmentVariable($k, $envs[$k], "Process") }
    try {
        $p = Start-Process -FilePath $python -ArgumentList $argList -WorkingDirectory $workdir -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $Logs "$name.out.log") -RedirectStandardError (Join-Path $Logs "$name.err.log")
    } finally {
        foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k], "Process") }
    }
    return $p
}

function Wait-Health($url, $name, $proc) {
    for ($i = 0; $i -lt 90; $i++) {
        if ($proc.HasExited) { throw "$name termino antes de arrancar; ver $Logs\$name.err.log" }
        try { $r = Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 2; if ($r.StatusCode -eq 200) { Write-Host "  $name listo"; return } } catch { }
        Start-Sleep -Milliseconds 700
    }
    throw "$name no respondio en $url; ver $Logs\$name.err.log"
}

$exit = 1
try {
    # credenciales de prueba generadas al vuelo (no se guardan)
    $docPass = [Convert]::ToBase64String((1..12 | ForEach-Object { Get-Random -Maximum 256 }) -as [byte[]]).TrimEnd("=").Replace("+", "a").Replace("/", "b")
    $env:SMOKE_PW = $docPass
    $docHash = (& "$Root\services\chat_web\.venv\Scripts\python.exe" -c "import bcrypt,os; print(bcrypt.hashpw(os.environ['SMOKE_PW'].encode(), bcrypt.gensalt(rounds=4)).decode())").Trim()
    Remove-Item Env:SMOKE_PW
    $sessionSecret = [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }) -as [byte[]])

    Write-Host "Arrancando servicios (logs en $Logs)"
    $mcp = Start-Svc "mcp" "$Root\services\mcp_server\.venv\Scripts\python.exe" @("-m", "steward_mcp") "$Root\services\mcp_server" @{
        BACKEND_MODE = "fake"; MCP_TOKEN = "dev"; AUTH_MODE = "bearer"; HOST = "127.0.0.1"; PORT = "8000"; DATABASE_URL = ""; QDRANT_URL = "" }
    $procs += $mcp
    Wait-Health "http://127.0.0.1:8000/healthz" "mcp" $mcp

    $agent = Start-Svc "agent" "$Root\services\agent_api\.venv\Scripts\python.exe" @("-m", "uvicorn", "steward_agents.app:app_factory", "--factory", "--host", "127.0.0.1", "--port", "8080") "$Root\services\agent_api" @{
        LLM_MODE = "fake"; MCP_URL = "http://127.0.0.1:8000/mcp"; MCP_TOKEN = "dev"; AGENT_API_TOKEN = "dev"; DATABASE_URL = ""; LANGSMITH_TRACING = "false" }
    $procs += $agent
    Wait-Health "http://127.0.0.1:8080/healthz" "agent" $agent

    $chat = Start-Svc "chat" "$Root\services\chat_web\.venv\Scripts\python.exe" @("-m", "uvicorn", "steward_chat.main:app", "--host", "127.0.0.1", "--port", "8081") "$Root\services\chat_web" @{
        AGENT_API_URL = "http://127.0.0.1:8080"; AGENT_API_TOKEN = "dev"; DOCENTE_USER = "docente"; DOCENTE_PASS_HASH = $docHash; SESSION_SECRET = $sessionSecret }
    $procs += $chat
    Wait-Health "http://127.0.0.1:8081/healthz" "chat" $chat

    $env:AGENT_URL = "http://127.0.0.1:8080"; $env:AGENT_TOKEN = "dev"; $env:CHAT_URL = "http://127.0.0.1:8081"
    $env:DOCENTE_USER = "docente"; $env:DOCENTE_PASS = $docPass
    & "$Root\services\agent_api\.venv\Scripts\python.exe" "$Root\scripts\smoke_local.py"
    $exit = $LASTEXITCODE
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    $exit = 1
} finally {
    Remove-Item Env:DOCENTE_PASS -ErrorAction SilentlyContinue
    foreach ($p in $procs) { Stop-Tree $p }
    Write-Host "Procesos detenidos."
}
if ($exit -eq 0) { Write-Host "SMOKE: PASS" -ForegroundColor Green } else { Write-Host "SMOKE: FAIL" -ForegroundColor Red }
exit $exit

# Smoke local extremo a extremo, todo en modo fake (sin Claude, AWS, Neon, Qdrant ni LangSmith):
#   mcp_server (BACKEND_MODE=fake, :8000)  <-HTTP-  agent_api (LLM_MODE=fake, MCP real por HTTP, :8080)  <-  chat_web (:8081)
# Luego ejecuta scripts/smoke_local.py y detiene los procesos. Uso:  powershell -File scripts\smoke_local.ps1
# Modo -Real: MCP contra AWS real (perfil default), Neon y Qdrant de .env; el LLM sigue en fake. Al final
# revoca los grants de prueba de andres. Uso (carga .env sin imprimir valores):
#   powershell -File scripts\Invoke-WithEnv.ps1 powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_local.ps1 -Real
# Modo -Serve: levanta los servicios y los deja corriendo para probar en el navegador (http://127.0.0.1:8081);
# la clave de prueba del docente se escribe en -PassFile (nunca en pantalla). Ctrl+C o matar el proceso para salir.
# Modo -LlmReal (con -Real): el agent_api usa Claude (ANTHROPIC_API_KEY de .env) en vez del simulador.
param([switch]$Real, [switch]$Serve, [switch]$LlmReal, [string]$PassFile = "")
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
    $mcpEnv = @{ BACKEND_MODE = "fake"; MCP_TOKEN = "dev"; AUTH_MODE = "bearer"; HOST = "127.0.0.1"; PORT = "8000"; DATABASE_URL = ""; QDRANT_URL = "" }
    $agentEnv = @{ LLM_MODE = "fake"; MCP_URL = "http://127.0.0.1:8000/mcp"; MCP_TOKEN = "dev"; AGENT_API_TOKEN = "dev"; DATABASE_URL = ""; LANGSMITH_TRACING = "false" }
    if ($Real) {
        if (-not $env:AWS_READER_ROLE_ARN -or -not $env:DATABASE_URL) { throw "Modo -Real: faltan variables de .env (usa scripts\Invoke-WithEnv.ps1)" }
        # sin DATABASE_URL/QDRANT_URL en la tabla: se heredan de .env
        $mcpEnv = @{ BACKEND_MODE = "aws"; AWS_AUTH_MODE = "sts"; AWS_PROFILE = "default"; MCP_TOKEN = "dev"; AUTH_MODE = "bearer"; HOST = "127.0.0.1"; PORT = "8000" }
        $agentEnv = @{ LLM_MODE = "fake"; MCP_URL = "http://127.0.0.1:8000/mcp"; MCP_TOKEN = "dev"; AGENT_API_TOKEN = "dev"; LANGSMITH_TRACING = "false" }
        if ($LlmReal) {
            if (-not $env:ANTHROPIC_API_KEY) { throw "-LlmReal: falta ANTHROPIC_API_KEY en .env" }
            $agentEnv.LLM_MODE = "real"
        }
        Write-Host "Modo REAL: MCP contra AWS + Neon + Qdrant; LLM $($agentEnv.LLM_MODE)"
    }
    $mcp = Start-Svc "mcp" "$Root\services\mcp_server\.venv\Scripts\python.exe" @("-m", "steward_mcp") "$Root\services\mcp_server" $mcpEnv
    $procs += $mcp
    Wait-Health "http://127.0.0.1:8000/healthz" "mcp" $mcp

    $agent = Start-Svc "agent" "$Root\services\agent_api\.venv\Scripts\python.exe" @("-m", "steward_agents", "--host", "127.0.0.1", "--port", "8080") "$Root\services\agent_api" $agentEnv
    $procs += $agent
    Wait-Health "http://127.0.0.1:8080/healthz" "agent" $agent

    $chat = Start-Svc "chat" "$Root\services\chat_web\.venv\Scripts\python.exe" @("-m", "uvicorn", "steward_chat.main:app", "--host", "127.0.0.1", "--port", "8081") "$Root\services\chat_web" @{
        AGENT_API_URL = "http://127.0.0.1:8080"; AGENT_API_TOKEN = "dev"; DOCENTE_USER = "docente"; DOCENTE_PASS_HASH = $docHash; SESSION_SECRET = $sessionSecret }
    $procs += $chat
    Wait-Health "http://127.0.0.1:8081/healthz" "chat" $chat

    $env:AGENT_URL = "http://127.0.0.1:8080"; $env:AGENT_TOKEN = "dev"; $env:CHAT_URL = "http://127.0.0.1:8081"
    $env:DOCENTE_USER = "docente"; $env:DOCENTE_PASS = $docPass
    if ($Serve) {
        if ($PassFile) { [IO.File]::WriteAllText($PassFile, $docPass, (New-Object Text.UTF8Encoding $false)) }
        Write-Host "SERVE: chat en http://127.0.0.1:8081 (usuario docente). Esperando a que se detenga chat_web..."
        Wait-Process -Id $chat.Id
        $exit = 0
    } else {
        & "$Root\services\agent_api\.venv\Scripts\python.exe" "$Root\scripts\smoke_local.py"
        $exit = $LASTEXITCODE
    }
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    $exit = 1
} finally {
    Remove-Item Env:DOCENTE_PASS -ErrorAction SilentlyContinue
    foreach ($p in $procs) { Stop-Tree $p }
    Write-Host "Procesos detenidos."
    if ($Real) {
        Write-Host "Limpiando grants de prueba en AWS"
        $env:AWS_PROFILE = "default"
        & "$Root\services\mcp_server\.venv\Scripts\python.exe" "$Root\scripts\cleanup_grants.py" andres
    }
}
if ($exit -eq 0) { Write-Host "SMOKE: PASS" -ForegroundColor Green } else { Write-Host "SMOKE: FAIL" -ForegroundColor Red }
exit $exit

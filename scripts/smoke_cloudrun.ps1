# Smoke contra los servicios desplegados en Cloud Run (agent_api privado -> MCP privado -> AWS real).
# Autentica con un ID token de tu usuario de gcloud (invoker del proyecto) y usa el token interno del
# agent_api leido de Secret Manager a una variable de entorno, sin imprimirlo. El login web del docente
# se omite (lo prueba el humano en el navegador). Al final revoca los grants de prueba de andres:
#   powershell -File scripts\Invoke-WithEnv.ps1 powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_cloudrun.ps1
param([string]$ProjectId = "dev-arquitectura-jcorchuelom", [string]$Region = "us-east4")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = "$Root\services\agent_api\.venv\Scripts\python.exe"
function Get-GOut { $prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"; $o = & gcloud.cmd @args 2>$null; $ErrorActionPreference = $prev; return ($o | Out-String).Trim() }
$exit = 1
try {
    $env:AGENT_URL = Get-GOut run services describe steward-agents --region $Region --project $ProjectId --format "value(status.url)"
    $env:AGENT_TOKEN = Get-GOut secrets versions access latest --secret agent-api-token --project $ProjectId
    $env:AGENT_BEARER = Get-GOut auth print-identity-token
    if (-not $env:AGENT_URL -or -not $env:AGENT_TOKEN -or -not $env:AGENT_BEARER) { throw "faltan URL, token interno o ID token" }
    $env:DOCENTE_PASS = ""
    Write-Host "Probando $env:AGENT_URL"
    & $Py "$Root\scripts\smoke_local.py"
    $exit = $LASTEXITCODE
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
} finally {
    Remove-Item Env:AGENT_TOKEN, Env:AGENT_BEARER -ErrorAction SilentlyContinue
    if ($env:AWS_READER_ROLE_ARN) {
        Write-Host "Limpiando grants de prueba en AWS"
        $env:AWS_PROFILE = "default"
        & "$Root\services\mcp_server\.venv\Scripts\python.exe" "$Root\scripts\cleanup_grants.py" andres
    }
}
if ($exit -eq 0) { Write-Host "SMOKE CLOUD RUN: PASS" -ForegroundColor Green } else { Write-Host "SMOKE CLOUD RUN: FAIL" -ForegroundColor Red }
exit $exit

# Despliegue completo a Google Cloud Run desde Windows PowerShell 5.1+. Equivalente a deploy.sh.
#
# Uso (desde la raiz del repo):
#   $env:PROJECT_ID = "mi-proyecto"; $env:REGION = "us-central1"; $env:BILLING_ACCOUNT = "XXXXXX-XXXXXX-XXXXXX"
#   # opcional: $env:ANTHROPIC_API_KEY, QDRANT_API_KEY, DATABASE_URL, LANGSMITH_API_KEY, QDRANT_URL,
#   #           DOCENTE_PASSWORD (o DOCENTE_PASS_HASH), AWS_READER_ROLE_ARN, AWS_EXECUTOR_ROLE_ARN,
#   #           AWS_PERSONA_ROLE_PREFIX, ATHENA_RESULTS_S3. Los que falten se piden SIN eco.
#   .\infra\gcp\deploy.ps1                      # todos los pasos
#   .\infra\gcp\deploy.ps1 -Steps secrets,build # solo algunos
# Pasos: apis registry sa secrets build iam scheduler budget wif info
#
# Los secretos nunca se imprimen: se leen del entorno o con Read-Host -AsSecureString, se escriben a un archivo
# temporal SIN salto de linea final (piping desde PowerShell agregaria CRLF) y se suben con --data-file.
param([string[]]$Steps = @("apis", "registry", "sa", "secrets", "build", "iam", "scheduler", "budget", "info"))

$ErrorActionPreference = "Stop"
function Get-Cfg($name, $default = "") { $v = [Environment]::GetEnvironmentVariable($name); if ($v) { $v } else { $default } }

$ProjectId = Get-Cfg "PROJECT_ID"
if (-not $ProjectId) { throw "Define `$env:PROJECT_ID" }
$Region = Get-Cfg "REGION" "us-central1"
$Repo = Get-Cfg "REPO" "steward"
$RuntimeSa = "steward-runtime"
$RuntimeSaEmail = "$RuntimeSa@$ProjectId.iam.gserviceaccount.com"
$BudgetUsd = Get-Cfg "BUDGET_USD" "30"
$Tag = Get-Cfg "TAG" (Get-Date -Format "yyyyMMddHHmmss")

# Invoca gcloud y falla si el codigo de salida != 0 (en PS 5.1 stderr nativo no debe tratarse como excepcion).
function Invoke-G {
    $prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    & gcloud @args
    $code = $LASTEXITCODE; $ErrorActionPreference = $prev
    if ($code -ne 0) { throw "gcloud $($args -join ' ') fallo con codigo $code" }
}
function Test-G {  # devuelve $true si el comando gcloud termina con 0, sin ruido
    $prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    & gcloud @args *> $null
    $ok = ($LASTEXITCODE -eq 0); $ErrorActionPreference = $prev
    return $ok
}
function Get-G { $prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"; $o = & gcloud @args 2>$null; $ErrorActionPreference = $prev; return ($o -join "`n").Trim() }

Invoke-G config set project $ProjectId | Out-Null
$ProjectNumber = Get-G projects describe $ProjectId --format "value(projectNumber)"

function Read-SecretValue($label) {
    $s = Read-Host -AsSecureString "Valor para $label"
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

function Set-SecretValue([string]$Name, [string]$Value) {
    $tmp = [IO.Path]::GetTempFileName()
    try {
        [IO.File]::WriteAllText($tmp, $Value, (New-Object Text.UTF8Encoding $false))
        if (Test-G secrets describe $Name) { Invoke-G secrets versions add $Name "--data-file=$tmp" | Out-Null }
        else { Invoke-G secrets create $Name --replication-policy=automatic "--data-file=$tmp" | Out-Null }
    } finally { Remove-Item $tmp -Force -ErrorAction SilentlyContinue }
    Write-Host "secreto ${Name}: ok"
}

function Set-SecretFromEnv([string]$Name, [string]$Var, [switch]$Optional) {
    $v = Get-Cfg $Var
    if (-not $v -and $Optional) {
        # Cloud Run exige que el secreto exista; se guarda un marcador y la funcion queda apagada.
        if (Test-G secrets describe $Name) { Write-Host "secreto ${Name}: ya existe (sin valor nuevo en $Var)"; return }
        $v = "unset"
    }
    if (-not $v) { $v = Read-SecretValue "$Name ($Var)" }
    Set-SecretValue $Name $v
}

function Set-RandomSecret([string]$Name) {
    if ((Test-G secrets describe $Name) -and (Get-Cfg "ROTATE" "0") -ne "1") { Write-Host "secreto ${Name}: ya existe"; return }
    $bytes = New-Object byte[] 48
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $v = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")
    Set-SecretValue $Name $v
}

function Step-Apis {
    Invoke-G services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com `
        secretmanager.googleapis.com cloudscheduler.googleapis.com billingbudgets.googleapis.com `
        iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com cloudresourcemanager.googleapis.com
}

function Step-Registry {
    if (-not (Test-G artifacts repositories describe $Repo --location $Region)) {
        Invoke-G artifacts repositories create $Repo --repository-format=docker --location $Region --description "Imagenes del Data Steward Agent"
    }
}

function Step-Sa {
    if (-not (Test-G iam service-accounts describe $RuntimeSaEmail)) {
        Invoke-G iam service-accounts create $RuntimeSa --display-name "Data Steward runtime"
    }
    foreach ($role in "roles/secretmanager.secretAccessor", "roles/logging.logWriter") {
        Invoke-G projects add-iam-policy-binding $ProjectId --member "serviceAccount:$RuntimeSaEmail" --role $role --condition=None | Out-Null
    }
    foreach ($sa in "$ProjectNumber-compute@developer.gserviceaccount.com", "$ProjectNumber@cloudbuild.gserviceaccount.com") {
        foreach ($role in "roles/run.admin", "roles/artifactregistry.writer", "roles/logging.logWriter", "roles/storage.objectViewer") {
            Test-G projects add-iam-policy-binding $ProjectId --member "serviceAccount:$sa" --role $role --condition=None | Out-Null
        }
        Test-G iam service-accounts add-iam-policy-binding $RuntimeSaEmail --member "serviceAccount:$sa" --role roles/iam.serviceAccountUser | Out-Null
    }
    Write-Host "ID unico de $RuntimeSaEmail (para la trust policy de AWS):"
    Get-G iam service-accounts describe $RuntimeSaEmail --format "value(uniqueId)"
}

function Step-Secrets {
    Set-SecretFromEnv "anthropic-api-key" "ANTHROPIC_API_KEY"
    Set-SecretFromEnv "qdrant-api-key" "QDRANT_API_KEY"
    Set-SecretFromEnv "database-url" "DATABASE_URL"
    Set-SecretFromEnv "langsmith-api-key" "LANGSMITH_API_KEY" -Optional
    Set-RandomSecret "mcp-token"
    Set-RandomSecret "agent-api-token"
    Set-RandomSecret "session-secret"
    $hash = Get-Cfg "DOCENTE_PASS_HASH"
    if (-not $hash) {
        $pw = Get-Cfg "DOCENTE_PASSWORD"
        if (-not $pw) { $pw = Read-SecretValue "clave del docente" }
        # La clave viaja por una variable de entorno del proceso (Unicode intacto), no por argumentos ni stdin:
        # el pipe de PowerShell 5.1 agrega CRLF y recodifica a la pagina de la consola, y el hash no coincidia.
        $py = "import bcrypt,os; print(bcrypt.hashpw(os.environ['STEWARD_PW_TMP'].encode('utf-8'), bcrypt.gensalt(12)).decode())"
        $venvPy = Join-Path $PSScriptRoot "..\..\services\chat_web\.venv\Scripts\python.exe"
        $exe = if (Test-Path $venvPy) { $venvPy } else { "py" }
        $env:STEWARD_PW_TMP = $pw
        try { $hash = (& $exe -c $py).Trim() } finally { Remove-Item Env:STEWARD_PW_TMP -ErrorAction SilentlyContinue }
        if (-not $hash.StartsWith('$2')) { throw "No se pudo generar el hash bcrypt (instala bcrypt: pip install bcrypt)" }
    }
    Set-SecretValue "docente-pass-hash" $hash
}

function Step-Build {
    $subs = @(
        "_REGION=$Region", "_REPO=$Repo", "_TAG=$Tag", "_RUNTIME_SA=$RuntimeSa",
        "_DOCENTE_USER=$(Get-Cfg 'DOCENTE_USER' 'docente')", "_QDRANT_URL=$(Get-Cfg 'QDRANT_URL')",
        "_AWS_REGION=$(Get-Cfg 'AWS_REGION' 'us-east-1')", "_AWS_READER_ROLE_ARN=$(Get-Cfg 'AWS_READER_ROLE_ARN')",
        "_AWS_EXECUTOR_ROLE_ARN=$(Get-Cfg 'AWS_EXECUTOR_ROLE_ARN')", "_AWS_PERSONA_ROLE_PREFIX=$(Get-Cfg 'AWS_PERSONA_ROLE_PREFIX')",
        "_ATHENA_WORKGROUP=$(Get-Cfg 'ATHENA_WORKGROUP' 'wg_governance')", "_ATHENA_RESULTS_S3=$(Get-Cfg 'ATHENA_RESULTS_S3')",
        "_LLM_MODE=$(Get-Cfg 'DEPLOY_LLM_MODE' 'real')",
        "_LANGSMITH_TRACING=$(if (Get-Cfg 'LANGSMITH_API_KEY') { 'true' } else { 'false' })",
        "_LANGSMITH_WORKSPACE_ID=$(Get-Cfg 'LANGSMITH_WORKSPACE_ID')"
    ) -join ","
    Invoke-G builds submit . --config infra/gcp/cloudbuild.yaml --substitutions $subs
}

function Step-Iam {
    foreach ($svc in "steward-mcp", "steward-agents") {
        Invoke-G run services add-iam-policy-binding $svc --region $Region --member "serviceAccount:$RuntimeSaEmail" --role roles/run.invoker | Out-Null
    }
}

function Step-Scheduler {
    $mcpUrl = Get-G run services describe steward-mcp --region $Region --format "value(status.url)"
    $common = @("--location", $Region, "--schedule=0 3 * * *", "--time-zone=America/Bogota", "--http-method=POST",
        "--uri=$mcpUrl/admin/revocar-vencidos", "--oidc-service-account-email=$RuntimeSaEmail", "--oidc-token-audience=$mcpUrl")
    if (Test-G scheduler jobs describe steward-revocar-vencidos --location $Region) {
        Invoke-G scheduler jobs update http steward-revocar-vencidos @common
    } else {
        Invoke-G scheduler jobs create http steward-revocar-vencidos @common
    }
}

function Step-Budget {
    $ba = Get-Cfg "BILLING_ACCOUNT"
    if (-not $ba) { throw "Define `$env:BILLING_ACCOUNT (gcloud billing accounts list)" }
    # El monto va en la moneda de la cuenta de facturacion (p. ej. COP): con otra moneda la API responde INVALID_ARGUMENT.
    # BUDGET_AMOUNT (en esa moneda) tiene prioridad; si no, BUDGET_USD solo sirve para cuentas en USD.
    $moneda = Get-G billing accounts describe $ba --format "value(currencyCode)"
    if (-not $moneda) { $moneda = "USD" }
    $monto = Get-Cfg "BUDGET_AMOUNT" $BudgetUsd
    if ($moneda -ne "USD" -and -not (Get-Cfg "BUDGET_AMOUNT")) { throw "La cuenta factura en ${moneda}: define `$env:BUDGET_AMOUNT en $moneda" }
    try {
        # El filtro exige el NUMERO del proyecto, no su ID.
        Invoke-G billing budgets create "--billing-account=$ba" "--display-name=steward-$ProjectId" "--budget-amount=$monto$moneda" `
            "--filter-projects=projects/$ProjectNumber" --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0
    } catch { Write-Warning "Presupuesto no creado (quiza ya existe): gcloud billing budgets list --billing-account=$ba" }
}

function Step-Wif {   # opcional: GitHub Actions -> GCP sin llaves JSON
    $gh = Get-Cfg "GITHUB_REPO"
    if (-not $gh) { throw "Define `$env:GITHUB_REPO = 'owner/repo'" }
    if (-not (Test-G iam workload-identity-pools describe github --location=global)) {
        Invoke-G iam workload-identity-pools create github --location=global --display-name "GitHub Actions"
    }
    if (-not (Test-G iam workload-identity-pools providers describe github --location=global --workload-identity-pool=github)) {
        Invoke-G iam workload-identity-pools providers create-oidc github --location=global --workload-identity-pool=github `
            --issuer-uri "https://token.actions.githubusercontent.com" `
            --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository" `
            --attribute-condition "assertion.repository=='$gh'"
    }
    $dep = "steward-deployer@$ProjectId.iam.gserviceaccount.com"
    if (-not (Test-G iam service-accounts describe $dep)) { Invoke-G iam service-accounts create steward-deployer }
    foreach ($role in "roles/cloudbuild.builds.editor", "roles/serviceusage.serviceUsageConsumer", "roles/storage.admin", "roles/run.viewer") {
        Invoke-G projects add-iam-policy-binding $ProjectId --member "serviceAccount:$dep" --role $role --condition=None | Out-Null
    }
    Invoke-G iam service-accounts add-iam-policy-binding "$ProjectNumber-compute@developer.gserviceaccount.com" --member "serviceAccount:$dep" --role roles/iam.serviceAccountUser | Out-Null
    Invoke-G iam service-accounts add-iam-policy-binding $dep --role roles/iam.workloadIdentityUser `
        --member "principalSet://iam.googleapis.com/projects/$ProjectNumber/locations/global/workloadIdentityPools/github/attribute.repository/$gh" | Out-Null
    Write-Host "GCP_WIF_PROVIDER=projects/$ProjectNumber/locations/global/workloadIdentityPools/github/providers/github"
    Write-Host "GCP_DEPLOYER_SA=$dep"
}

function Step-Info {
    Write-Host "URL del chat (entrega esta al docente):"
    Get-G run services describe steward-chat --region $Region --format "value(status.url)"
    Write-Host "ID unico de $RuntimeSaEmail (AWS trust policy, condicion accounts.google.com:sub):"
    Get-G iam service-accounts describe $RuntimeSaEmail --format "value(uniqueId)"
}

foreach ($s in ($Steps -join "," -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {  # -File pasa "a,b" como un solo texto
    Write-Host "== paso: $s =="
    & "Step-$((Get-Culture).TextInfo.ToTitleCase($s))"
}

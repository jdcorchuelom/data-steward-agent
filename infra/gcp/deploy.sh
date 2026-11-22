#!/usr/bin/env bash
# Despliegue completo a Google Cloud Run (Linux/macOS/Cloud Shell). Equivalente a deploy.ps1.
#
# Uso (desde la raíz del repo):
#   export PROJECT_ID=mi-proyecto REGION=us-central1 BILLING_ACCOUNT=XXXXXX-XXXXXX-XXXXXX
#   export ANTHROPIC_API_KEY=... QDRANT_API_KEY=... DATABASE_URL=... LANGSMITH_API_KEY=...   # o te los pide sin eco
#   export QDRANT_URL=https://xxxx.qdrant.io  DOCENTE_PASSWORD=...                           # o DOCENTE_PASS_HASH
#   export AWS_READER_ROLE_ARN=... AWS_EXECUTOR_ROLE_ARN=... AWS_PERSONA_ROLE_PREFIX=... ATHENA_RESULTS_S3=...
#   bash infra/gcp/deploy.sh [paso ...]     # sin argumentos corre todos: apis registry sa secrets build iam scheduler budget wif info
#
# Los secretos nunca se imprimen ni quedan en el historial: se leen del entorno o con `read -s`, se escriben a un
# archivo temporal (sin salto de línea final) y se suben con --data-file.
set -euo pipefail

: "${PROJECT_ID:?define PROJECT_ID}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-steward}"
RUNTIME_SA="steward-runtime"
RUNTIME_SA_EMAIL="${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
BUDGET_USD="${BUDGET_USD:-30}"
TAG="${TAG:-$(date +%Y%m%d%H%M%S)}"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"

gcloud config set project "$PROJECT_ID" >/dev/null

step_apis() {
  gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
    secretmanager.googleapis.com cloudscheduler.googleapis.com billingbudgets.googleapis.com \
    iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com cloudresourcemanager.googleapis.com
}

step_registry() {
  gcloud artifacts repositories describe "$REPO" --location "$REGION" >/dev/null 2>&1 || \
    gcloud artifacts repositories create "$REPO" --repository-format=docker --location "$REGION" \
      --description="Imagenes del Data Steward Agent"
}

step_sa() {
  gcloud iam service-accounts describe "$RUNTIME_SA_EMAIL" >/dev/null 2>&1 || \
    gcloud iam service-accounts create "$RUNTIME_SA" --display-name="Data Steward runtime"
  for role in roles/secretmanager.secretAccessor roles/logging.logWriter; do
    gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${RUNTIME_SA_EMAIL}" \
      --role="$role" --condition=None >/dev/null
  done
  # Cloud Build (SA por defecto del proyecto y SA clásica) construye, sube y despliega usando steward-runtime.
  for sa in "${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" "${PROJECT_NUMBER}@cloudbuild.gserviceaccount.com"; do
    for role in roles/run.admin roles/artifactregistry.writer roles/logging.logWriter roles/storage.objectViewer; do
      gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${sa}" --role="$role" \
        --condition=None >/dev/null 2>&1 || true
    done
    gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA_EMAIL" --member="serviceAccount:${sa}" \
      --role=roles/iam.serviceAccountUser >/dev/null 2>&1 || true
  done
  echo "ID unico de ${RUNTIME_SA_EMAIL} (para la trust policy de AWS):"
  gcloud iam service-accounts describe "$RUNTIME_SA_EMAIL" --format='value(uniqueId)'
}

# put_secret NAME VALOR_EN_VARIABLE_DE_ENTORNO  (pide el valor con read -s si la variable no existe)
put_secret() {
  local name="$1" var="$2" value tmp
  value="${!var:-}"
  if [ -z "$value" ]; then read -r -s -p "Valor para ${name} (${var}): " value; echo; fi
  tmp="$(mktemp)"; chmod 600 "$tmp"; printf '%s' "$value" > "$tmp"
  if gcloud secrets describe "$name" >/dev/null 2>&1; then
    gcloud secrets versions add "$name" --data-file="$tmp" >/dev/null
  else
    gcloud secrets create "$name" --replication-policy=automatic --data-file="$tmp" >/dev/null
  fi
  shred -u "$tmp" 2>/dev/null || rm -f "$tmp"
  echo "secreto ${name}: ok"
}

rand_secret() {  # genera 48 bytes aleatorios en base64url y lo guarda como secreto, solo si no existe
  local name="$1"
  if gcloud secrets describe "$name" >/dev/null 2>&1 && [ "${ROTATE:-0}" != "1" ]; then echo "secreto ${name}: ya existe"; return; fi
  local v; v="$(openssl rand -base64 48 | tr '+/' '-_' | tr -d '=\n')"
  GEN_VALUE="$v" put_secret "$name" GEN_VALUE; unset GEN_VALUE
}

step_secrets() {
  put_secret anthropic-api-key ANTHROPIC_API_KEY
  put_secret qdrant-api-key QDRANT_API_KEY
  put_secret database-url DATABASE_URL
  put_secret langsmith-api-key LANGSMITH_API_KEY
  rand_secret mcp-token
  rand_secret agent-api-token
  rand_secret session-secret
  if [ -z "${DOCENTE_PASS_HASH:-}" ]; then
    if [ -z "${DOCENTE_PASSWORD:-}" ]; then read -r -s -p "Clave del docente: " DOCENTE_PASSWORD; echo; fi
    # la clave viaja por stdin, no por argumentos
    DOCENTE_PASS_HASH="$(printf '%s' "$DOCENTE_PASSWORD" | python3 -c 'import bcrypt,sys; print(bcrypt.hashpw(sys.stdin.read().encode(), bcrypt.gensalt(12)).decode())')"
    unset DOCENTE_PASSWORD
  fi
  put_secret docente-pass-hash DOCENTE_PASS_HASH
}

step_build() {
  gcloud builds submit . --config infra/gcp/cloudbuild.yaml --substitutions \
"_REGION=${REGION},_REPO=${REPO},_TAG=${TAG},_RUNTIME_SA=${RUNTIME_SA},_DOCENTE_USER=${DOCENTE_USER:-docente},\
_QDRANT_URL=${QDRANT_URL:-},_AWS_REGION=${AWS_REGION:-us-east-1},_AWS_READER_ROLE_ARN=${AWS_READER_ROLE_ARN:-},\
_AWS_EXECUTOR_ROLE_ARN=${AWS_EXECUTOR_ROLE_ARN:-},_AWS_PERSONA_ROLE_PREFIX=${AWS_PERSONA_ROLE_PREFIX:-},\
_ATHENA_WORKGROUP=${ATHENA_WORKGROUP:-wg_governance},_ATHENA_RESULTS_S3=${ATHENA_RESULTS_S3:-}"
}

step_iam() {
  # Servicios privados: steward-runtime (usado por agents y chat) puede invocar MCP y agent_api.
  for svc in steward-mcp steward-agents; do
    gcloud run services add-iam-policy-binding "$svc" --region "$REGION" \
      --member="serviceAccount:${RUNTIME_SA_EMAIL}" --role=roles/run.invoker >/dev/null
  done
}

step_scheduler() {
  local mcp_url; mcp_url="$(gcloud run services describe steward-mcp --region "$REGION" --format='value(status.url)')"
  local args=(--location "$REGION" --schedule="0 3 * * *" --time-zone="America/Bogota" --http-method=POST
    --uri="${mcp_url}/admin/revocar-vencidos" --oidc-service-account-email="$RUNTIME_SA_EMAIL"
    --oidc-token-audience="$mcp_url")
  if gcloud scheduler jobs describe steward-revocar-vencidos --location "$REGION" >/dev/null 2>&1; then
    gcloud scheduler jobs update http steward-revocar-vencidos "${args[@]}"
  else
    gcloud scheduler jobs create http steward-revocar-vencidos "${args[@]}"
  fi
}

step_budget() {
  : "${BILLING_ACCOUNT:?define BILLING_ACCOUNT (gcloud billing accounts list)}"
  gcloud billing budgets create --billing-account="$BILLING_ACCOUNT" --display-name="steward-${PROJECT_ID}" \
    --budget-amount="${BUDGET_USD}USD" --filter-projects="projects/${PROJECT_ID}" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0 || \
    echo "Presupuesto no creado (quiza ya existe). Revisa: gcloud billing budgets list --billing-account=$BILLING_ACCOUNT"
}

# Opcional: Workload Identity Federation para que GitHub Actions despliegue sin llaves JSON.
step_wif() {
  : "${GITHUB_REPO:?define GITHUB_REPO=owner/repo}"
  gcloud iam workload-identity-pools describe github --location=global >/dev/null 2>&1 || \
    gcloud iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
  gcloud iam workload-identity-pools providers describe github --location=global --workload-identity-pool=github >/dev/null 2>&1 || \
    gcloud iam workload-identity-pools providers create-oidc github --location=global --workload-identity-pool=github \
      --issuer-uri="https://token.actions.githubusercontent.com" \
      --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
      --attribute-condition="assertion.repository=='${GITHUB_REPO}'"
  local dep="steward-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
  gcloud iam service-accounts describe "$dep" >/dev/null 2>&1 || gcloud iam service-accounts create steward-deployer
  for role in roles/cloudbuild.builds.editor roles/serviceusage.serviceUsageConsumer roles/storage.admin roles/run.viewer; do
    gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${dep}" --role="$role" --condition=None >/dev/null
  done
  gcloud iam service-accounts add-iam-policy-binding "${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
    --member="serviceAccount:${dep}" --role=roles/iam.serviceAccountUser >/dev/null
  gcloud iam service-accounts add-iam-policy-binding "$dep" --role=roles/iam.workloadIdentityUser \
    --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github/attribute.repository/${GITHUB_REPO}"
  echo "GCP_WIF_PROVIDER=projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github/providers/github"
  echo "GCP_DEPLOYER_SA=${dep}"
}

step_info() {
  echo "URL del chat (entrega esta al docente):"
  gcloud run services describe steward-chat --region "$REGION" --format='value(status.url)'
  echo "ID unico de ${RUNTIME_SA_EMAIL} (AWS trust policy, condicion accounts.google.com:sub):"
  gcloud iam service-accounts describe "$RUNTIME_SA_EMAIL" --format='value(uniqueId)'
}

STEPS=("$@")
[ ${#STEPS[@]} -eq 0 ] && STEPS=(apis registry sa secrets build iam scheduler budget info)
for s in "${STEPS[@]}"; do echo "== paso: $s =="; "step_$s"; done

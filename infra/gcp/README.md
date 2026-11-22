# Despliegue en Google Cloud Run

Tres servicios, todos con `min-instances=0` y `max-instances=3` (escalan a cero: costo ~0 sin tráfico):

| Servicio | Imagen (Artifact Registry `steward`) | Acceso | Memoria | Notas |
| --- | --- | --- | --- | --- |
| `steward-mcp` | `steward-mcp` | **privado** (`--no-allow-unauthenticated`) | 2 GiB | fastembed (ONNX) + AWS por federación |
| `steward-agents` | `steward-agents` | **privado** | 2 GiB, 2 CPU | spaCy/Presidio del guardrail + LangGraph |
| `steward-chat` | `steward-chat` | **público** (URL para el docente) | 512 MiB | login con `DOCENTE_USER` / `DOCENTE_PASS_HASH` |

Los privados solo los invoca la cuenta de servicio `steward-runtime` con un ID token de Google (chat -> agents -> mcp).
Todos los secretos viven en Secret Manager y se montan con `--set-secrets`; nunca están en el código ni en la imagen.

| Secreto | Lo usa | Origen |
| --- | --- | --- |
| `anthropic-api-key` | agents | tu llave (entorno o prompt sin eco) |
| `qdrant-api-key` | mcp | Qdrant Cloud |
| `database-url` | mcp, agents | cadena de conexión de Neon |
| `langsmith-api-key` | agents | LangSmith |
| `mcp-token` | (solo uso local) | generado al azar por el script; en Cloud Run el MCP usa `AUTH_MODE=none` + IAM y agent_api le manda un ID token (`MCP_AUDIENCE`) |
| `agent-api-token` | agents, chat | generado al azar |
| `session-secret` | chat | generado al azar |
| `docente-pass-hash` | chat | hash bcrypt de la clave del docente |

## Orden de ejecución

Desde la raíz del repo. Windows: `.\infra\gcp\deploy.ps1`; Linux/macOS/Cloud Shell: `bash infra/gcp/deploy.sh`.
Ambos aceptan pasos sueltos (`-Steps secrets,build` / `bash infra/gcp/deploy.sh secrets build`).

0. Prerrequisitos: `gcloud auth login`, un proyecto con facturación activa, `Python` con `bcrypt` (para el hash del docente).
   Define `PROJECT_ID`, `REGION` (por defecto `us-central1`), `BILLING_ACCOUNT` (`gcloud billing accounts list`).
1. **apis**: habilita Run, Cloud Build, Artifact Registry, Secret Manager, Scheduler, Billing Budgets, IAM, STS.
2. **registry**: crea el repo Docker `steward` en Artifact Registry.
3. **sa**: crea `steward-runtime` con `secretmanager.secretAccessor` y `logging.logWriter`; da a Cloud Build los permisos de
   despliegue. **Imprime el ID único** de la cuenta (ver más abajo).
4. **secrets**: crea/actualiza los 8 secretos. Los valores salen de variables de entorno (`ANTHROPIC_API_KEY`,
   `QDRANT_API_KEY`, `DATABASE_URL`, `LANGSMITH_API_KEY`, `DOCENTE_PASSWORD` o `DOCENTE_PASS_HASH`) o se piden sin eco. Se
   escriben a un archivo temporal sin salto de línea y se suben con `--data-file`; no se imprimen.
5. **build**: `gcloud builds submit` con `cloudbuild.yaml`: construye las 3 imágenes, las sube y despliega
   `steward-mcp` -> `steward-agents` (recibe la URL del MCP) -> `steward-chat` (recibe la URL de agents). Pasa también las
   variables de AWS (`AWS_READER_ROLE_ARN`, `AWS_EXECUTOR_ROLE_ARN`, `AWS_PERSONA_ROLE_PREFIX`, `ATHENA_RESULTS_S3`, `QDRANT_URL`).
6. **iam**: otorga `roles/run.invoker` a `steward-runtime` sobre `steward-mcp` y `steward-agents` (requiere que existan).
7. **scheduler**: job `steward-revocar-vencidos` (diario 03:00, `America/Bogota`) que hace `POST <mcp>/admin/revocar-vencidos`
   con token OIDC de `steward-runtime` y audiencia = URL del MCP.
8. **budget**: presupuesto mensual (`BUDGET_USD`, 30 por defecto) con alertas al 50 %, 90 % y 100 %.
9. **wif** (opcional): Workload Identity Federation para que GitHub Actions despliegue sin llaves JSON. Define
   `GITHUB_REPO=owner/repo`; imprime los valores para los secretos del repo `GCP_WIF_PROVIDER` y `GCP_DEPLOYER_SA`
   (más las variables `GCP_PROJECT_ID` y `GCP_REGION`). Ver `.github/workflows/deploy.yml`.
10. **info**: imprime la URL pública del chat y el ID único de `steward-runtime`.

Primera vez: ejecuta todo en orden (`iam` y `scheduler` necesitan que `build` haya creado los servicios). Después, cada push a
`main` redespliega por GitHub Actions (CI -> Eval Gate -> Cloud Build).

## ID único de la cuenta de servicio (trust policy de AWS)

El `mcp_server` en Cloud Run obtiene un ID token de Google y lo cambia por credenciales AWS temporales
(`AssumeRoleWithWebIdentity`). La trust policy del rol `steward-reader` / `steward-grant-executor` debe fijar quién puede asumirlo:

```bash
gcloud iam service-accounts describe steward-runtime@PROJECT_ID.iam.gserviceaccount.com --format='value(uniqueId)'
```

```json
{
  "Effect": "Allow",
  "Principal": {"Federated": "accounts.google.com"},
  "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {"StringEquals": {"accounts.google.com:sub": "<UNIQUE_ID>", "accounts.google.com:aud": "<UNIQUE_ID>"}}
}
```

Con `AssumeRoleWithWebIdentity` el `aud` del token de Google es el ID único de la cuenta cuando se usa el token del servidor de
metadatos sin audiencia personalizada; si el MCP pide una audiencia propia, usa esa audiencia en la condición `aud`.

## Comprobaciones y operación

```bash
URL=$(gcloud run services describe steward-chat --region us-central1 --format='value(status.url)')
curl -s "$URL/healthz"                                   # {"ok": true}
gcloud run services logs read steward-agents --region us-central1 --limit 50
gcloud scheduler jobs run steward-revocar-vencidos --location us-central1   # prueba manual de la revocación
```

Rotar un secreto: `ROTATE=1 ... deploy secrets` y luego redesplegar (`build`) para que las instancias tomen `latest`.
Apagar todo: `gcloud run services delete steward-chat steward-agents steward-mcp --region us-central1` y borrar el job y el repo.

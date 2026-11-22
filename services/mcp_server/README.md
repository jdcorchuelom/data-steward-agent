# steward_mcp - Data Steward MCP server

"An MCP that does not trust the model." FastMCP (official `mcp` SDK, pinned `<2`) over Streamable HTTP at
`:8000/mcp`. The LLM proposes; deterministic code decides (`policy.py`, rules R01-R09 read from
`config/policy.yaml`); a human owner approves; a separate AWS role executes.

## Layout

```
src/steward_mcp/
  server.py     FastMCP app, 9 tools, skill:// resources, /healthz, /admin/*, bearer middleware
  service.py    tool logic: pydantic validation, rate limit, audit, structural checks
  policy.py     evaluar(solicitud, perfil, catalogo) -> Decision(estado, regla_citada, ajustes)
  masking.py    pattern detection + masking (cedula_co/pa, dni_pe, curp, rfc, nif/nie, email, telefono, pan+Luhn, iban)
  search.py     Qdrant hybrid (dense multilingual + BM25, RRF) with in-memory BM25 fallback
  indexer.py    `py -m steward_mcp.indexer`
  store.py      Postgres (psycopg3, db/schema.sql) or in-memory
  backends/     Lakehouse interface; fake.py (in-memory) and aws.py (Glue + Lake Formation + Athena)
```

## Run locally (fake backend, no cloud)

```powershell
cd services\mcp_server
py -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[search,dev]"
$env:MCP_TOKEN = "dev-token"          # any local secret
$env:BACKEND_MODE = "fake"            # catalog from data/catalog/catalog.json
.\.venv\Scripts\python -m steward_mcp.server
# health:  curl http://localhost:8000/healthz
```

Without `DATABASE_URL` the state lives in memory (lost on restart); without `QDRANT_URL` search uses the
in-memory BM25 fallback. Tests: `.\.venv\Scripts\python -m pytest -q` (offline, ~4 s).

## Run against AWS

```powershell
$env:BACKEND_MODE = "aws"
$env:AWS_REGION = "us-east-1"
$env:AWS_READER_ROLE_ARN = "arn:aws:iam::<acct>:role/steward-reader"
$env:AWS_EXECUTOR_ROLE_ARN = "arn:aws:iam::<acct>:role/steward-grant-executor"
$env:AWS_PERSONA_ROLE_PREFIX = "arn:aws:iam::<acct>:role/persona-"
$env:ATHENA_WORKGROUP = "wg_governance"
$env:ATHENA_RESULTS_S3 = "s3://<bucket>/athena-results/"
$env:AWS_AUTH_MODE = "sts"            # sts | web_identity
```

Identities: reads (Glue `get_table`, LF `get_resource_lf_tags`/`list_permissions`/`get_data_cells_filter`, Athena
sampling) use `steward-reader`; writes (`create_data_cells_filter`, `grant_permissions`, `revoke_permissions`,
`delete_data_cells_filter`, `add_lf_tags_to_resource`) use `steward-grant-executor`; `verificar_acceso` assumes
`persona-<usuario>` and runs `SELECT * ... LIMIT 5` in `wg_governance` (AccessDenied / "Insufficient Lake
Formation permission" -> `permitido=false`).

- `AWS_AUTH_MODE=sts`: `sts:AssumeRole` with the ambient credentials (laptop profile, ECS, EC2).
- `AWS_AUTH_MODE=web_identity` (Cloud Run): `sts:AssumeRoleWithWebIdentity` with a Google ID token read from
  `AWS_WEB_IDENTITY_TOKEN_FILE`, or fetched from the GCP metadata server with audience
  `AWS_WEB_IDENTITY_AUDIENCE`. The AWS roles need an IAM OIDC provider for `https://accounts.google.com` whose
  trust policy matches the service account `sub`/`aud`.

Credentials are cached per role and refreshed 5 minutes before expiry. Nothing is written to disk.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BACKEND_MODE` | `fake` | `fake` or `aws` |
| `MCP_TOKEN` | - | bearer token (required when `AUTH_MODE=bearer`; server refuses to start without it) |
| `AUTH_MODE` | `bearer` | `bearer` or `none` (behind Cloud Run IAM) |
| `CATALOG_PATH` | `<repo>/data/catalog/catalog.json` | catalog (CONTRACTS section 3) |
| `POLICY_PATH`, `PERSONAS_PATH` | `<repo>/config/*.yaml` | policy and personas |
| `SKILLS_DIR` | `<repo>/skills` | `skill://` resources; a missing dir is tolerated |
| `DATABASE_URL` | - | Postgres/Neon (psycopg3); in-memory store when unset |
| `QDRANT_URL`, `QDRANT_API_KEY` | - | hybrid search; in-memory BM25 when unset |
| `AWS_REGION`, `AWS_READER_ROLE_ARN`, `AWS_EXECUTOR_ROLE_ARN`, `AWS_PERSONA_ROLE_PREFIX`, `ATHENA_WORKGROUP`, `ATHENA_RESULTS_S3` | see CONTRACTS | AWS mode |
| `AWS_AUTH_MODE`, `AWS_WEB_IDENTITY_AUDIENCE`, `AWS_WEB_IDENTITY_TOKEN_FILE` | `sts` | credential acquisition |
| `REQUIRE_PREVIEW` | `0` | `1` = `crear_solicitud(confirmado=true)` fails unless the same arguments were previewed with `confirmado=false` in the last 15 min (per-process memory) |
| `STATELESS_HTTP` | `1` | stateless MCP sessions (needed for multiple Cloud Run instances) |
| `HOST`, `PORT`, `LOG_LEVEL` | `0.0.0.0`, `8000`, `INFO` | |

## Tools (CONTRACTS section 4)

`buscar_datasets`, `describir_tabla`, `muestrear_columna`, `permisos_actuales`, `verificar_acceso`,
`crear_solicitud`, `proponer_tags`, `ejecutar_grant`, `aplicar_tags`. Resources: `skill://index`, `skill://<nombre>`.
Errors always have the shape `{"error": {"code", "mensaje"}}` (codes: `validacion`, `tabla_no_existe`,
`columna_no_existe`, `usuario_desconocido`, `estado_invalido`, `aprobador_invalido`, `solicitud_no_existe`,
`rate_limited`, `usuario_no_coincide`, `owners_distintos`, `no_autorizado`, ...).

Structural limits (enforced here, not in prompts): two-step `crear_solicitud`; `ejecutar_grant` needs
state `aprobada` and `aprobado_por` == table owner (and re-runs the policy); `aplicar_tags` needs
`aprobada_steward` and `gob_steward`; 20 calls/user/minute; every call is audited with the sha256 of the
canonical JSON of its arguments (never the text); `muestrear_columna` returns only pattern counts and masked
examples. If the caller forwards `X-Steward-User`, it must match the `usuario` argument.

## Admin endpoints (token protected)

- `POST /admin/revocar-vencidos` - revokes expired grants (Cloud Scheduler hits it daily). Lake Formation has no
  native expiry, so this is what enforces `plazo_dias`.
- `POST /admin/decidir-solicitud` `{id_solicitud, aprobar, aprobado_por, comentario}` and
  `POST /admin/decidir-propuesta` `{id_propuesta, aprobar, aprobado_por, pii?, fin_sensible?}`: owner / steward
  decisions for deployments without a shared DB (agent_api inbox). With a shared `DATABASE_URL` the inbox can
  write the `solicitudes` row directly.
- `GET /admin/solicitudes?owner=&usuario=&estado=`, `GET /admin/propuestas?estado=`, `GET /healthz` (open).

## Cloud Run: IAM instead of the bearer token

Deploy with `--no-allow-unauthenticated` and `AUTH_MODE=none`. Cloud Run validates the Google ID token
(`Authorization: Bearer <id_token>`, audience = service URL) of any caller holding `roles/run.invoker` *before* the
request reaches the container. agent_api and Cloud Scheduler use service accounts with that role (Scheduler: HTTP
target with OIDC token, URL `https://<service>/admin/revocar-vencidos`). The local `MCP_TOKEN` path is then unused.

## Search

`QDRANT_URL` set: collection `catalogo`, dense = fastembed
`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384-d, ~220 MB, multilingual incl. Spanish),
sparse = `Qdrant/bm25` (IDF modifier), fused with RRF through the Query API (`prefetch` + `FusionQuery`).
Index: `$env:QDRANT_URL="http://localhost:6333"; .\.venv\Scripts\python -m steward_mcp.indexer` (`--dry-run` counts docs).
Models download on first use (Hugging Face). Unset: tiny in-memory BM25 (no downloads).

## Test with MCP Inspector

```powershell
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP, URL: http://localhost:8000/mcp
# Headers: Authorization = Bearer dev-token   (Inspector "Authentication" -> custom header)
```
Try `buscar_datasets {"texto":"cuentas de tarjeta"}`, then `crear_solicitud` with `confirmado=false`.
In fake mode, approve with
`curl -X POST localhost:8000/admin/decidir-solicitud -H "Authorization: Bearer dev-token" -d '{"id_solicitud":"<id>","aprobar":true,"aprobado_por":"ow_riesgo"}'`
and then call `ejecutar_grant` and `verificar_acceso`.

## Docker

```powershell
docker build -f services/mcp_server/Dockerfile -t steward-mcp .   # from the repo root
docker run -p 8000:8000 -e MCP_TOKEN=dev-token steward-mcp
```

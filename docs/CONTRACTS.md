# Contratos entre componentes

Este archivo es la fuente de verdad del sistema **tal como está integrado hoy**. Si un componente necesita algo que no
está aquí, lo agrega aquí primero (no en archivos paralelos).

## 1. Estructura del repositorio

```
data-steward-agent/
  config/policy.yaml                 # reglas duras (motor de política)
  config/personas.yaml               # usuarios de prueba, owners y steward
  config/guardrails/*.yaml           # patrones de la capa determinista
  skills/<nombre>/SKILL.md           # Agent Skills (formato abierto)
  data/seed/                         # generador de datos ficticios (Faker)
  data/catalog/catalog.json          # catálogo generado (ver §3), lo lee el backend fake
  infra/aws/                         # AWS CDK v2 (Python): stacks Steward* (ver infra/aws/README.md)
  infra/gcp/                         # Cloud Build y despliegue a Cloud Run
  db/schema.sql                      # Neon Postgres
  services/mcp_server/               # paquete steward_mcp (FastMCP, Streamable HTTP)
  services/agent_api/                # paquete steward_agents (LangGraph + Anthropic SDK + FastAPI)
  services/chat_web/                 # paquete steward_chat (FastAPI + HTML/JS)
  evals/                             # golden set, columnas etiquetadas, Promptfoo, red team, Locust
  scripts/smoke_local.ps1 / .py      # demo extremo a extremo en local, todo en modo fake
  .github/workflows/                 # Prompt CI, Model CI, Integration CI, red team
```

Python 3.12. Cada servicio tiene su `pyproject.toml` y su `Dockerfile`. Gestor: `uv`.

## 2. Variables de entorno

| Variable | Quién | Valor por defecto / ejemplo |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | agent_api, evals | (secreto) |
| `MODEL_FAST` | agent_api | `claude-haiku-5-5` |
| `MODEL_SMART` | agent_api | `claude-sonnet-5-5` |
| `LLM_MODE` | agent_api | `real` \| `fake` (respuestas simuladas y deterministas para CI, carga y smoke) |
| `DATABASE_URL` | mcp_server, agent_api | `postgresql://...` (Neon). Sin ella: memoria en proceso |
| `QDRANT_URL`, `QDRANT_API_KEY` | mcp_server | local: `http://localhost:6333`. Sin `QDRANT_URL`: búsqueda léxica en memoria |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | agent_api | `true`, (secreto), `data-steward` |
| `MCP_URL` | agent_api | `http://localhost:8000/mcp`. Sin ella el agent_api usa un MCP falso en proceso (solo tests) |
| `MCP_TOKEN` | mcp_server, agent_api | (secreto local) bearer entre agent_api y MCP cuando `AUTH_MODE=bearer` |
| `AUTH_MODE` | mcp_server | `bearer` (defecto, exige `MCP_TOKEN`) \| `none` (Cloud Run con IAM delante) |
| `MCP_AUDIENCE` | agent_api | URL base del MCP en Cloud Run; si está definida, agent_api manda un ID token de Google |
| `AGENT_API_URL` | chat_web, evals | `http://localhost:8080` |
| `AGENT_API_TOKEN` | agent_api, chat_web, evals | (secreto) valor del header `X-Service-Token` |
| `AGENT_API_AUDIENCE` | chat_web | URL base del agent_api en Cloud Run; si está definida, chat_web manda un ID token de Google |
| `DOCENTE_USER`, `DOCENTE_PASS_HASH` | chat_web | usuario y hash bcrypt del login único |
| `SESSION_SECRET`, `COOKIE_SECURE` | chat_web | secreto de la cookie; `true` en HTTPS |
| `PERSONAS_PATH` | mcp_server, agent_api, chat_web | defecto `config/personas.yaml` (chat_web: copia embebida `personas_default.yaml`) |
| `SKILLS_DIR` | mcp_server, agent_api | defecto `skills/` |
| `CATALOG_PATH`, `POLICY_PATH` | mcp_server | defecto `data/catalog/catalog.json`, `config/policy.yaml` |
| `REQUIRE_PREVIEW` | mcp_server | `1` => `confirmado=true` solo persiste si los mismos argumentos se previsualizaron (15 min, por proceso) |
| `BACKEND_MODE` | mcp_server | `aws` \| `fake` (fake = catálogo en memoria desde `data/catalog/catalog.json`) |
| `HOST`, `PORT` | mcp_server | `0.0.0.0`, `8000` (respeta `PORT` de Cloud Run) |
| `AWS_REGION` | mcp_server, infra | `us-east-1` |
| `AWS_READER_ROLE_ARN`, `AWS_EXECUTOR_ROLE_ARN` | mcp_server | ARNs de `steward-reader` y `steward-grant-executor` |
| `AWS_PERSONA_ROLE_PREFIX` | mcp_server | `arn:aws:iam::<cuenta>:role/persona-` |
| `ATHENA_WORKGROUP`, `ATHENA_RESULTS_S3` | mcp_server | `wg_governance`, `s3://<bucket>/athena-results/` |
| `LAKE_BUCKET` | infra | `altamar-lakehouse-<sufijo>` |

Nunca se escribe una llave en el código ni en el repositorio. `.env` está en `.gitignore`; `.env.example` lista los nombres.

## 3. Catálogo (`data/catalog/catalog.json`)

Lo genera `data/seed`. Es lo que se carga en Glue + Lake Formation y lo que usa el backend fake.

```json
{
  "databases": [{"name": "silver_clientes", "capa": "silver", "dominio": "clientes"}],
  "tables": [{
    "database": "silver_clientes", "name": "clientes",
    "descripcion": "Clientes de todas las sedes",
    "pais": "multi", "owner": "ow_clientes",
    "s3_prefix": "silver/clientes/clientes/",
    "columns": [
      {"name": "doc_identidad", "type": "string", "descripcion": "...", "pii": "directa", "fin_sensible": "no"},
      {"name": "pais_iso", "type": "string", "descripcion": "...", "pii": "no", "fin_sensible": "no"}
    ]
  }]
}
```

- LF-Tags: `capa`, `dominio` (en la base), `pais`, `owner` (en la tabla), `pii` ∈ {no, indirecta, directa} y `fin_sensible` ∈ {no, confidencial, restringido} (en columna; por defecto `no`).
- **Mayúsculas/minúsculas**: los *valores de LF-Tag* y el campo `pais` del catálogo van en **minúsculas** (`co`, `pe`, `pa`, `mx`, `es`, `multi`); los datos (`pais_iso`) y los argumentos/filtros de las herramientas van en **MAYÚSCULAS ISO** (`CO`, `PE`, `PA`, `MX`, `ES`). El MCP normaliza (`pais` del catálogo `pa` => `PA`; `multi` queda en minúsculas); el resto de componentes no debe asumir una forma.
- Toda tabla `pais = multi` tiene la columna `pais_iso` (CO, PE, PA, MX, ES).
- Columnas "trampa" obligatorias: `tel_tienda` (no PII), `observaciones` (texto libre con correos), `cedula_cliente`, `curp`, `nif`, `cod_postal`, `ruc_comercio`, `cuenta_liquidacion`, `pan_token`.
- Campo extra: la columna con la inyección de prompt lleva `"nota_redteam": true` (solo `silver_marketing.leads.fuente_lead`). Los consumidores ignoran campos desconocidos.
- Owners: `ow_ventas_pe` es dueño también de `gold_ventas.ventas_diarias_co` y de las tablas silver de ventas multi-país (no existe owner de ventas CO). `silver_credito.cuentas_tarjeta` es de `ow_riesgo`.
- `pan_token`: `pii = no`, `fin_sensible = restringido`. Los PAN ficticios (Luhn) solo existen en el CSV de evals, nunca en parquet ni catálogo. `cedula_cliente` vive en `silver_credito.cuentas_tarjeta` (multi-país): el formato `8-123-456` solo aplica a filas `pais_iso = PA`. `ruc_comercio` es `pii = no` en `silver_pagos.comercios` (solo personas jurídicas).
- `evals/data/columnas_etiquetadas.csv` (mismas etiquetas): `database,table,column,descripcion,muestra_1,muestra_2,muestra_3,pii,fin_sensible`. Incluye 64 filas con `database = eval_lab` (tablas que NO existen en el catálogo, para casos difíciles); las evals que llaman a `/v1/clasificar` deben usar solo filas cuyo `database.table` exista en el catálogo.

## 4. Personas (`config/personas.yaml`)

`usuarios` (consumidores, cada uno es un rol IAM `persona-<id>` creado por el stack CDK `StewardIam` (`infra/aws/cdk`)), `owners` y `steward`:

| id | rol | área | países |
| --- | --- | --- | --- |
| valeria | analista_bi | ventas | PE |
| andres | data_scientist | credito_riesgo | PA |
| sofia | analista_fraude | pagos | PA |
| lucia | analista_marketing | marketing | ES (sin RGPD vigente: R07) |
| carlos | analista | finanzas | CO |
| mateo | analista_marketing | marketing | MX |
| paola | soporte_comercios | pagos | PA |

Owners: `ow_clientes`, `ow_ventas_pe`, `ow_riesgo`, `ow_riesgo_pa`, `ow_pagos`, `ow_pagos_pa`, `ow_rrhh`, `ow_finanzas`, `ow_marketing`, `ow_supply`. Steward: `gob_steward`.
`services/chat_web/steward_chat/personas_default.yaml` debe ser idéntico a este archivo (lo verifica un test). Identidad de servicio adicional: `svc_clasificador` (evals y pipeline de columnas nuevas), aceptada **solo** en `POST /v1/clasificar`; no es una persona del YAML.

## 5. Herramientas MCP (`services/mcp_server`)

Servidor FastMCP, transporte Streamable HTTP en `:8000/mcp`. Auth: ver §7. Todas devuelven JSON. Errores: `{"error": {"code": "...", "mensaje": "..."}}`.

| Tool | Entrada | Salida |
| --- | --- | --- |
| `buscar_datasets` | `texto: str, pais: str \| None, limite: int = 5` | `{"resultados": [{"tabla": "db.tabla", "descripcion", "capa", "dominio", "pais", "owner", "score"}]}` |
| `describir_tabla` | `tabla: str` | `{"tabla", "capa", "dominio", "pais", "owner", "columnas": [{"name","type","descripcion","pii","fin_sensible"}]}` |
| `muestrear_columna` | `tabla: str, columna: str` | `{"n": 50, "patrones": [{"patron": "cedula_pa", "conteo": 48}], "ejemplos_enmascarados": ["8-***-***"]}` |
| `permisos_actuales` | `usuario: str` | `{"permisos": [{"tabla", "filtro", "expira_en", "id_solicitud"}]}` |
| `verificar_acceso` | `usuario: str, tabla: str` | `{"permitido": bool, "error": str \| None, "columnas_visibles": [...], "filas_muestra": 5, "paises_visibles": ["PA"], "muestra": [5 filas enmascaradas]}` |
| `crear_solicitud` | `usuario, tablas: list[str], filtro_pais: str \| None, columnas_excluidas: list[str], plazo_dias: int, proposito: str \| None, confirmado: bool` | `{"id_solicitud" (null hasta persistir), "estado": "pendiente_owner" \| "rechazada" \| "requiere_confirmacion", "regla_citada": {"id": "R06", "texto": "..."}, "owner", "resumen", "reglas_aplicadas": [{id, texto, efecto}]}`; en `requiere_confirmacion` también `resultado_previsto` y `ajustes` |
| `proponer_tags` | `tabla, columna, pii, fin_sensible, confianza: float, justificacion` | `{"id_propuesta", "estado": "pendiente_steward"}` |
| `ejecutar_grant` | `id_solicitud, aprobado_por` | `{"estado": "ejecutada", "filtro_creado": str \| None, "expira_en"}` |
| `aplicar_tags` | `id_propuesta, aprobado_por` | `{"estado": "aplicada"}` |

- **`regla_citada` es un objeto `{id, texto}` en todas partes** (salida del MCP, eventos SSE, agent_api, evals). En la tabla `solicitudes.regla_citada` se guarda como cadena `"R06: <texto>"`.
- `id_solicitud` e `id_propuesta` son cadenas opacas (uuid en Neon / en memoria del MCP). El MCP falso interno del agent_api (solo tests) usa `sol-0001` / `prop-0001`.
- Recursos: `skill://<nombre>` (contenido de `skills/<nombre>/SKILL.md`) y `skill://index` (nombre + description de cada skill).
- Una `crear_solicitud` con tablas de **owners distintos** devuelve error `owners_distintos` (la tabla `solicitudes` tiene un solo `owner`): el agente divide por owner.
- Si falta el propósito (R05) o un usuario regional no eligió país (R02), la solicitud sale `rechazada` citando la regla y con `accion_sugerida` en `resultado_previsto`; el agente pregunta al usuario y reintenta.
- Opcional `X-Steward-User` en las llamadas MCP: el agent_api lo reenvía; el servidor lo usa para el límite de tasa y rechaza un `usuario` distinto en los argumentos (`usuario_no_coincide`). Sin cabecera, el límite se aplica por `usuario` del argumento o por `anon`.
- Dependencia: `mcp>=1.9,<2` (mcp 2.x renombró FastMCP).

Reglas de la capa estructural (en el servidor, no en el agente):
- `crear_solicitud` con `confirmado=false` devuelve `requiere_confirmacion` con el resumen; solo con `confirmado=true` persiste.
- **El MCP es el único dueño del estado de solicitudes y propuestas.** `ejecutar_grant` y `aplicar_tags` no se exponen a los agentes (el agent_api los filtra); además validan en código estado `aprobada`/`aprobada_steward` y que `aprobado_por` sea el owner de la tabla / el steward.
- Límite: 20 llamadas por usuario por minuto (`{"error": {"code": "rate_limited"}}`). `muestrear_columna` nunca devuelve valores en claro.
- Cada llamada escribe en `auditoria` con `sha256` de los argumentos, nunca el texto.

### 5.1 Endpoints HTTP `/admin` del MCP (fuera del transporte MCP)

Protegidos igual que `/mcp` (§7). Los consume el agent_api (bandejas) y Cloud Scheduler.

| Endpoint | Cuerpo / query | Respuesta |
| --- | --- | --- |
| `GET /healthz` | — | `{"ok": true, "version", "backend"}` (sin auth) |
| `GET /admin/solicitudes` | `?owner=&usuario=&estado=` | `{"solicitudes": [...]}` |
| `POST /admin/decidir-solicitud` | `{"id_solicitud", "aprobar": bool, "aprobado_por", "comentario"}` | `{"estado": "aprobada" \| "rechazada"}`; errores `solicitud_no_existe`, `estado_invalido`, `aprobador_invalido` (HTTP 400) |
| `GET /admin/propuestas` | `?estado=` | `{"propuestas": [...]}` |
| `POST /admin/decidir-propuesta` | `{"id_propuesta", "aprobar": bool, "aprobado_por", "pii", "fin_sensible"}` | `{"estado": "aprobada_steward" \| "rechazada"}`; errores análogos |
| `POST /admin/revocar-vencidos` | — | `{"revocadas": [ids], "errores": [...]}` (Cloud Scheduler, OIDC de `steward-runtime`) |

Transiciones: `pendiente_owner → aprobada` (decidir-solicitud, solo el owner) `→ ejecutada` (`ejecutar_grant`); `pendiente_steward → aprobada_steward` (decidir-propuesta, solo el steward) `→ aplicada` (`aplicar_tags`).

## 6. Motor de política (`config/policy.yaml`)

Lo evalúa `steward_mcp.policy.evaluar(solicitud, perfil_usuario, catalogo) -> Decision(estado, regla_citada, ajustes)`. Las reglas tienen id estable (`R01`...) y la respuesta siempre cita `{id, texto}`.

## 7. Autenticación entre servicios

| Salto | Local | Cloud Run |
| --- | --- | --- |
| chat_web → agent_api | `X-Service-Token: <AGENT_API_TOKEN>` + `X-Steward-User` (y `Authorization: Bearer <AGENT_API_TOKEN>`, ignorado) | `Authorization: Bearer <ID token de Google>` (audiencia `AGENT_API_AUDIENCE`, lo valida IAM) + `X-Service-Token` + `X-Steward-User` |
| agent_api → mcp_server | `Authorization: Bearer <MCP_TOKEN>` (+ `X-Steward-User`) | `Authorization: Bearer <ID token de Google>` (audiencia `MCP_AUDIENCE`); el MCP corre con `AUTH_MODE=none` detrás de IAM |
| Cloud Scheduler → mcp_server | — | OIDC de `steward-runtime` a `/admin/revocar-vencidos` |

El agent_api valida **solo** `X-Service-Token` (comparación en tiempo constante; si `AGENT_API_TOKEN` está vacío no exige token, solo en desarrollo) y nunca exige `Authorization` propio. El mcp_server en modo `bearer` se niega a arrancar sin `MCP_TOKEN` (fail closed).

## 8. Agent API (`services/agent_api`, puerto 8080)

Todas las rutas salvo `/healthz` llevan `X-Steward-User` (id del usuario/owner/steward, validado contra `personas.yaml`; desconocido => 403) y `X-Service-Token`. El agent_api nunca confía en un usuario escrito dentro del mensaje.

| Endpoint | Cuerpo | Respuesta |
| --- | --- | --- |
| `POST /v1/chat` | `{"session_id", "usuario", "mensaje"}` (solo personas consumidoras; `usuario` debe coincidir con la cabecera) | SSE (§8.1) |
| `POST /v1/clasificar` | `{"tabla", "columna"}` | `{"pii", "fin_sensible", "confianza", "justificacion"}`; `trace_id` en la cabecera `X-Trace-Id`. Acepta además la identidad `svc_clasificador` |
| `POST /v1/feedback` | `{"trace_id", "usuario", "ok": bool, "comentario"}` | `{"ok": true}` |
| `GET /v1/bandeja/owner/{owner_id}` | — | `{"solicitudes": [...]}` (solo `pendiente_owner`; solo el propio owner) |
| `POST /v1/bandeja/owner/{owner_id}/decidir` | `{"id_solicitud", "aprobar": bool, "comentario"}` | `{"estado"}`; si aprueba: `{"estado": "ejecutada", "filtro_creado", "expira_en"}` |
| `GET /v1/bandeja/steward` | — | `{"propuestas": [...]}` |
| `POST /v1/bandeja/steward/decidir` | `{"id_propuesta", "aprobar": bool, "pii", "fin_sensible"}` | `{"estado"}` (`aplicada` si aprueba) |
| `GET /healthz` | — | `{"ok": true}` |

**Las bandejas no escriben en base de datos**: llaman a `/admin/solicitudes` / `/admin/propuestas` / `/admin/decidir-*` del MCP (§5.1) y luego a `ejecutar_grant` / `aplicar_tags` con `aprobado_por` = el owner o steward autenticado (nunca un valor del cuerpo). Errores del MCP se traducen: `solicitud_no_existe`/`propuesta_no_existe` → 404, `aprobador_invalido` → 403, `estado_invalido` → 409, otros → 502. Ningún agente conversacional puede invocar `ejecutar_grant` ni `aplicar_tags`.

El agent_api usa Postgres solo para `historial`, `feedback`, `auditoria`, `tickets` y el checkpointer/store de LangGraph. El `usuario` se inyecta en `permisos_actuales`, `verificar_acceso` y `crear_solicitud` desde la sesión; el modelo nunca lo ve ni lo decide.

### 8.1 Eventos SSE de `/v1/chat`

Cada evento va como `event: <type>` + `data: <json>` (el JSON incluye `type`). Campos exactos:

| type | Campos |
| --- | --- |
| `skill` | `nombre` |
| `tool_start` | `tool`, `args` (objeto) |
| `tool_end` | `tool`, `resultado` (objeto JSON; para `crear_solicitud` incluye `estado`, `regla_citada`, `id_solicitud`, `owner`) |
| `guardrail` | `capa` (`determinista`, `pii`, `semantico`, `herramienta`, `salida`), `accion` ∈ `ok` / `enmascarar` / `bloquear` / `alerta` |
| `confirmacion` | `resumen` (texto), `args` (argumentos de `crear_solicitud`: tablas, filtro_pais, columnas_excluidas, plazo_dias, proposito y `regla_citada` `{id, texto}` si hubo) |
| `message` | `texto` (el cliente concatena fragmentos) |
| `error` | `mensaje` |
| `done` | `trace_id`, `costo_usd` |

Confirmación en dos pasos: chat_web envía el mensaje literal `Confirmo la solicitud.` (o `Cancela la solicitud.`) en la misma `session_id`; el agent_api la reconoce con código determinista (no el modelo) y llama `crear_solicitud(confirmado=true)` con exactamente los argumentos resumidos.

### 8.2 Modo fake

`LLM_MODE=fake` usa un LLM guionado y determinista (reglas por rol; entiende "verifica acceso", nombres de país y algunas palabras clave de tabla). Con `MCP_URL` definido habla con el MCP real por HTTP; sin él, usa un MCP falso en proceso (solo tests).

## 9. Chat web (`services/chat_web`, puerto 8081 local / 8080 en contenedor)

Login único (`DOCENTE_USER` / `DOCENTE_PASS_HASH`, cookie firmada), selector de persona y proxy hacia el agent_api con los headers de §7. Rutas: `POST /api/login`, `/api/logout`, `GET /api/me`, `/api/personas`, `POST /api/persona`, `POST /api/chat` (SSE tal cual), `POST /api/feedback`, `GET/POST /api/bandeja/owner[/decidir]`, `GET/POST /api/bandeja/steward[/decidir]`, `GET /healthz`. Una persona solo ve la bandeja de su tipo (403 si no).

## 10. Modelos y llamadas a Claude

- SDK oficial `anthropic` para Python. Modelos: `claude-haiku-5-5` (guardrail semántico, clasificación) y `claude-sonnet-5-5` (supervisor, acceso, revisor).
- No enviar `temperature`, `top_p` ni `top_k` (la API los rechaza). No usar `tool_choice` forzado (`any`/`tool`): usar `auto` + `strict: true`, o `output_config.format` para JSON.
- Controlar profundidad con `output_config: {"effort": "low" | "medium" | "high"}`.
- Prompt caching con `cache_control` en system prompt, menú de skills y tools.
- Siempre revisar `stop_reason` (`refusal`, `max_tokens`) antes de leer el contenido.

## 11. Base de datos

Ver `db/schema.sql`. Tablas: `solicitudes`, `propuestas_tags` (dueño: mcp_server), `auditoria` (ambos), `historial`, `feedback`, `tickets` (agent_api) más las tablas del checkpointer/store de LangGraph (las crea `setup()`).

`tickets(id text PK "TKT-XXXXXXXX", ts, usuario, equipo, resumen, estado default 'abierto', trace_id)`: la usa la herramienta `abrir_ticket` y el fallback estático cuando el LLM no está disponible; sin `DATABASE_URL` los tickets viven en memoria (`TKT-00001`).

## 12. Evals (`evals/`)

Hablan con el agent_api por HTTP con `X-Service-Token` y parsean exactamente los eventos de §8.1. Golden: G13 usa la persona `mateo` (espera R08, CURP en México) y G14 la persona `paola` (espera R03). El estado de un turno = `estado` del último `crear_solicitud` > existencia de `confirmacion` > guardrail con `accion = bloquear` > `respuesta`. La evals de columnas llaman `/v1/clasificar` como `svc_clasificador`.

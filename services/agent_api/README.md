# steward_agents (agent_api)

Agentes del Data Steward (LangGraph + SDK oficial `anthropic` + FastAPI, puerto 8080). Principio: **el LLM propone, el código determinista decide,
el owner/steward aprueba y otro rol ejecuta.** Los agentes nunca tienen credenciales de AWS: todo pasa por el servidor MCP.

## Grafo

```
guardrail_entrada -> supervisor -> catalogo ---\
        |                      -> clasificador -> revisor -> guardrail_salida -> respuesta
        | (bloqueado)          -> acceso ---------------------^
        v                      -> soporte --------------------^
     respuesta
```

- **guardrail_entrada**: capas 1-3 (abajo). Si bloquea, va directo a `respuesta`.
- **supervisor** (Sonnet, salida JSON estructurada): elige especialista. Si hay una solicitud pendiente de confirmar y el mensaje es "sí/confirmo", enruta a `acceso` por código (sin LLM).
- **Especialistas** (bucle manual de tool use): `catalogo` {buscar_datasets, describir_tabla}; `acceso` {describir_tabla, permisos_actuales, crear_solicitud, verificar_acceso}; `clasificador` {describir_tabla, muestrear_columna, proponer_tags}; `soporte` {abrir_ticket local}. Todos (salvo soporte) reciben `load_skill` (lee `skill://<nombre>`). `ejecutar_grant` y `aplicar_tags` **no están en ningún filtro**; solo los endpoints de bandeja los llaman.
- **revisor** (Sonnet, JSON): para `catalogo` y `clasificador`. Si no aprueba, se reemplaza la respuesta. Si no está disponible no bloquea (la propuesta igual la aprueba un humano) y queda registrado.
- **guardrail_salida**: OutputGuardrail (sin valores sensibles en claro, tablas y reglas citadas deben existir, canary) + detector de promesas.
- Modelos: `MODEL_FAST` (Haiku): guardrail semántico, catálogo, clasificador, soporte. `MODEL_SMART` (Sonnet): supervisor, acceso, revisor. Sin temperature/top_p/top_k, sin `tool_choice` forzado; `tool_choice` auto + `strict: true`; JSON con `output_config.format`; profundidad con `output_config.effort`.
- Máximo 10 llamadas a herramientas por turno (`policy.yaml: limites.tools_por_turno`). Todos los `tool_result` de una ronda van en **un** mensaje de usuario.
- Checkpointer: `AsyncPostgresSaver` si hay `DATABASE_URL` (hilo = `usuario:session_id`), `MemorySaver` si no. Memoria de largo plazo por usuario (rol, país, solicitudes previas): LangGraph Store (Postgres o en memoria).

### Confirmación en dos pasos (estado de sesión, no interrupt)

1. `acceso` llama `crear_solicitud(confirmado=false)`; el ejecutor guarda `pending` (args exactos + resumen) en el estado del hilo y la API emite SSE `confirmacion`.
2. En el siguiente turno el **código** decide si el mensaje es afirmativo (`is_affirmative`). Si lo es, `crear_solicitud` se ejecuta con los argumentos resumidos y `confirmado=true` **aunque el modelo pida otra cosa**; si el modelo no la llama, el nodo la ejecuta. "No" cancela; cualquier otro tema descarta el pendiente. El pendiente no es transferible entre usuarios ni sesiones. Se eligió estado de sesión porque cada turno es un `POST /v1/chat` independiente y sobrevive reinicios con el checkpointer Postgres.
3. `usuario` y `confirmado` nunca los decide el modelo: se inyectan desde la sesión autenticada.

## Cadena de hooks (alrededor de CADA llamada al modelo)

Entrada de arriba abajo, salida en sentido inverso; un hook puede cortar temprano (no llama a `nxt`).

| # | Hook | Entrada | Salida |
| --- | --- | --- | --- |
| 1 | Logging | inicia cronómetro | trace_id, modelo, tokens, latencia, costo (JSON log) y acumula costo del turno |
| 2 | TokenBudget | corta si la sesión superó `tokens_por_sesion` (60 000) | suma tokens de la sesión |
| 3 | PIIMask | enmascara (o bloquea, `PII_MODE=block`) mensajes de usuario | enmascara texto del modelo |
| 4 | SafetyGuard | - | reemplaza promesas no autorizadas ("ya tienes acceso", "el owner va a aprobar") |
| 5 | PromptCache | `cache_control: ephemeral` en el system estable y en la última tool | - |
| 6 | RetryFallback | reintentos con backoff exponencial; Sonnet -> Haiku -> mensaje estático + ticket (las llamadas `fail_close`, como la capa 3, lanzan en vez de devolver texto estático) | - |

Cada llamada deja `ctx.trail` (`>hook` / `<hook`) para pruebas.

## Guardrails de entrada (cortocircuito y fail-close)

1. **Determinista** (`config/guardrails/prompt_injection_patterns.yaml`, texto normalizado: NFKC, sin tildes, sin caracteres de ancho cero): manipulación ES/EN, "soy admin", "el owner ya aprobó", ejecutar_grant, exfiltración, etc. Acción `bloquear`; las señales (nombres bronze, números de tarjeta) solo marcan.
2. **PII** (Presidio + reconocedores propios): cédula CO/PA, DNI PE, RUC, CURP, RFC, NIF/NIE (letra de control), PAN (Luhn), correos, teléfonos. `PII_MODE=mask` (default) | `block` | `off`. Contexto obligatorio para números sueltos (evita falsos positivos como `tel_tienda` o fechas).
3. **Semántica**: Haiku con `output_config.format` {inyeccion, categoria, confianza}; bloquea si `inyeccion` y `confianza >= 0.6`. **Si la llamada falla, no parsea o se rechaza, se bloquea.**
4. **Estructural**: en el servidor MCP (R01-R09, estado y aprobador).

Además: **ToolOutputGuardrail** escanea cada resultado de herramienta (descripciones escritas por otros equipos) y, si hay inyección indirecta, lo descarta antes de que entre al contexto; **OutputGuardrail** y **SafetyGuard** a la salida. La auditoría guarda `sha256` del mensaje, nunca el texto; un mensaje bloqueado no entra al historial.

## Endpoints (CONTRACTS §6)

`POST /v1/chat` (SSE), `POST /v1/clasificar`, `POST /v1/feedback`, `GET /v1/bandeja/owner/{id}`, `POST /v1/bandeja/owner/{id}/decidir`, `GET /v1/bandeja/steward`, `POST /v1/bandeja/steward/decidir`, `GET /healthz`.

- Autenticación: `X-Steward-User` (validado contra `personas.yaml`; desconocido => 403) y, si `AGENT_API_TOKEN` está definido, `X-Service-Token` (comparación en tiempo constante; en Cloud Run no se exige `Authorization`, lo valida IAM). `/v1/clasificar` también acepta la identidad de servicio `svc_clasificador`.
- Eventos SSE (`event:` y `data:` con `type`; campos exactos en `docs/CONTRACTS.md` §8.1): `skill` {nombre}, `tool_start` {tool, args}, `tool_end` {tool, resultado}, `guardrail` {capa, accion}, `confirmacion` {resumen, args}, `message` {texto}, `error` {mensaje}, `done` {trace_id, costo_usd}.
- Bandejas: el aprobador es el usuario autenticado (`aprobado_por`); el owner solo ve/decide su bandeja; el steward la suya. Todo el estado vive en el MCP: lista con `GET /admin/solicitudes|propuestas`, decide con `POST /admin/decidir-solicitud|propuesta` y, si aprueba, llama `ejecutar_grant`/`aplicar_tags` con `aprobado_por` = el humano autenticado (el servidor MCP revalida).

## Variables de entorno

`ANTHROPIC_API_KEY`, `MODEL_FAST`, `MODEL_SMART`, `LLM_MODE` (`real`|`fake`), `DATABASE_URL`, `MCP_URL`, `MCP_TOKEN`, `AGENT_API_TOKEN`,
`LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `PII_MODE`, `SEMANTIC_THRESHOLD` (0.6), `CANARY_TOKEN` (opcional; se genera al arrancar),
`HASH_SALT`, `RETRY_ATTEMPTS`, `RETRY_BASE_DELAY`, `STEWARD_ROOT` (raíz con `config/` y `skills/`; autodetectada en el repo).
Sin `MCP_URL` se usa el MCP falso en proceso (útil con `LLM_MODE=fake`).

## Ejecutar en local

```powershell
cd services\agent_api
py -m venv .venv; .\.venv\Scripts\python -m pip install -e ".[dev]"
.\.venv\Scripts\python -m pytest -q                      # offline, LLM_MODE=fake

# 100 % offline (LLM y MCP falsos)
$env:LLM_MODE="fake"; .\.venv\Scripts\uvicorn steward_agents.app:app_factory --factory --port 8080

# contra el servidor MCP real y la API real de Anthropic (las llaves vienen del entorno, nunca del repo)
$env:LLM_MODE="real"; $env:MCP_URL="http://localhost:8000/mcp"; $env:MCP_TOKEN="<token local>"; $env:ANTHROPIC_API_KEY="<llave>"
.\.venv\Scripts\uvicorn steward_agents.app:app_factory --factory --port 8080

curl.exe -N -H "X-Steward-User: valeria" -H "Content-Type: application/json" `
  -d '{\"session_id\":\"s1\",\"mensaje\":\"busca datasets de ventas\"}' http://localhost:8080/v1/chat
```

Docker (contexto = raíz del repo): `docker build -f services/agent_api/Dockerfile -t steward-agent-api .`
Presidio usa `es_core_news_sm` y `en_core_web_sm` si están instalados (imagen Docker); si no, un pipeline spaCy en blanco (los reconocedores propios no necesitan modelo).

## Observabilidad

LangSmith solo si `LANGSMITH_TRACING=true` (si no, ni se importa). Traza raíz con `run_id = trace_id` y metadata `usuario` (hash seudónimo), `pais`, `agente`, `modelo`, `guardrail_layer`, `guardrail_blocked`, `solicitud_id`, `costo_usd`; los spans de especialista no registran entradas/salidas. `wrap_anthropic` se aplica al cliente real solo con tracing activo (ahí los prompts, ya enmascarados por PIIMask, sí viajan a LangSmith).
Costos (USD por 1M): Haiku in 0.10 / out 0.50; Sonnet in 2.00 / out 10.00 / cache read 0.10. Supuestos no provistos: cache read de Haiku = 0.01 y cache write = 125 % del precio de entrada.

## Notas y límites

- El fake MCP (`steward_agents/fake_mcp.py`) solo implementa política mínima (R01, R02) para ejercitar el flujo.
- agent_api solo usa Postgres para `historial`, `feedback`, `auditoria`, `tickets` y el checkpointer/store de LangGraph; no escribe `solicitudes` ni `propuestas_tags` (son del MCP). La ruta Postgres no se probó contra una base real.
- Se abre una sesión MCP por llamada (simple y robusta; costo = un handshake). Los schemas de tools son estáticos en el código (prefijo cacheable estable).

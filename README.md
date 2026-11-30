# Data Steward Agent

Sistema multiagente con **Claude** que atiende **solicitudes de acceso a datos** y **clasifica columnas con PII y datos
financieros** sobre un **lakehouse real en AWS** (S3 + Glue + Lake Formation + Athena), para una empresa ficticia
(**Grupo Altamar**: retail, tarjeta de crédito propia y adquirencia de comercios en Colombia, Perú, Panamá, México y España).
Todos los datos son sintéticos.

> **El LLM propone, el código decide, un humano aprueba y otro rol ejecuta.** Todo acceso lo aprueba el owner de la tabla y
> toda etiqueta el steward; los permisos se aplican de verdad en Lake Formation.

**Pruébalo:** https://steward-chat-g3b6vtzihq-uk.a.run.app (usuario `docente`; la contraseña se entrega aparte) ·
guía de uso y guion de demo en [docs/DEMO.md](docs/DEMO.md).

## El problema

Un equipo de 3 data stewards atiende ~50 solicitudes de acceso y clasifica ~250 columnas nuevas por semana, a mano:

| Indicador | Hoy | Meta | Resultado |
| --- | --- | --- | --- |
| Tiempo del pedido al acceso (sin la espera del owner) | 3–5 días | < 4 h | **< 1 min** ✅ |
| Horas de steward por semana | ~50 h | < 10 h | **~5–6 h** (estimado) ✅ |
| Decisiones de acceso correctas según la política | sin medir | 100 % críticos | **100 %** (golden set) ✅ |
| Columnas sensibles detectadas | ~80 % | recall ≥ 95 %, precisión ≥ 90 % | **PII 93 % / 85 %** ⚠️ |
| Costo por solicitud | — | ≤ US$ 0,03 | **US$ 0,013** ✅ |

Cómo se midió cada uno, la evolución entre iteraciones y la meta no alcanzada:
[docs/REPORTE_PRUEBAS.md](docs/REPORTE_PRUEBAS.md).

## Cómo funciona

![Arquitectura](docs/img/arquitectura.png)

```
 navegador ─login─> chat_web (Cloud Run, público) ─ID token─> agent_api (Cloud Run, privado, LangGraph + Claude)
                                                                 │ guardrails · supervisor · 4 especialistas · revisor
                                                                 └─MCP─> mcp_server (Cloud Run, privado, FastMCP)
                                                                           │ motor de política R01–R09 · auditoría
                     Neon Postgres · Qdrant Cloud ◄────────────────────────┤
                     AWS: Glue · Lake Formation · Athena ◄── token de Google → credenciales temporales (sin llaves)
```

1. **Acceso**: el usuario pide en el chat → el agente busca la tabla y arma la solicitud → **el código aplica la política**
   (filtro por país, excluye columnas restringidas, recorta plazos o rechaza citando la regla) → el usuario confirma → **el
   owner aprueba** → se crea un *data cell filter* en Lake Formation → el usuario consulta en Athena y solo ve lo permitido.
2. **Clasificación**: llega una columna nueva → el agente muestrea 50 valores **enmascarados**, detecta patrones (cédulas,
   DNI, CURP, NIF, tarjetas, IBAN) y propone etiquetas con confianza y justificación → **el steward aprueba** → se aplican los
   LF-Tags en Lake Formation.

Diagramas, flujo de datos y **cada decisión de diseño justificada**: [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md).

## Los 8 bloques obligatorios

| Bloque | Cómo se cumple | Evidencia |
| --- | --- | --- |
| **Arquitectura** | Diagrama de componentes y flujos; tabla de decisiones con alternativas descartadas | [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md) |
| **Servidor MCP** | FastMCP (Streamable HTTP) con 9 herramientas propias: `buscar_datasets`, `describir_tabla`, `muestrear_columna`, `permisos_actuales`, `verificar_acceso`, `crear_solicitud`, `proponer_tags`, `ejecutar_grant`, `aplicar_tags` (las dos últimas no están expuestas al agente) | [services/mcp_server](services/mcp_server), [docs/CONTRACTS.md](docs/CONTRACTS.md) |
| **Skills** | 3 Agent Skills del dominio que el agente carga bajo demanda: clasificación PII LATAM, política de acceso, LF-Tags y filtros | [skills/](skills) |
| **Guardrails** | Entrada (patrones, PII con Presidio + reconocedores LATAM, semántico con Haiku), herramientas (identidad fijada por el sistema, límites de llamadas), salida (tablas y reglas reales, canary, PII), fallo cerrado. Última barrera: Lake Formation | [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md#seguridad-en-capas), [docs/COMPLIANCE.md](docs/COMPLIANCE.md) |
| **Trazabilidad** | Cada turno es una traza en **LangSmith** (proyecto `data-steward`, id = `trace_id` que muestra el chat): árbol con guardrails, supervisor, especialista, cada llamada a Claude (prompt enmascarado, tokens, latencia) y cada herramienta MCP (latencia y resultado). Además, la auditoría en Neon guarda herramientas, decisiones y guardrails (hash SHA-256 del texto, nunca el texto) y el chat muestra el costo por turno | LangSmith, tabla `auditoria`, [docs/DEMO.md](docs/DEMO.md#ver-la-traza-en-langsmith) |
| **Set de pruebas** | 285 tests automáticos; golden set de 20 casos, red team de 44 casos, recuperación y clasificación con Claude real; smokes contra la infraestructura real; gates en GitHub Actions antes de desplegar | [docs/REPORTE_PRUEBAS.md](docs/REPORTE_PRUEBAS.md), [evals/](evals) |
| **Despliegue en GCP** | 3 servicios en Cloud Run (us-east4), secretos en Secret Manager, Cloud Scheduler para revocar accesos vencidos; AWS en CDK | [infra/gcp](infra/gcp), [infra/aws](infra/aws) |
| **Uso real** | Chat web con login, selector de personas, bandejas de owner y steward, y pestaña **Lakehouse** que muestra el estado real en AWS | URL arriba, [docs/DEMO.md](docs/DEMO.md) |

Opcionales también presentes: **multiagente** (supervisor + especialistas), **humano en el circuito** (owner y steward) y
**RAG** (búsqueda híbrida en Qdrant sobre el catálogo).

## Modelos

**Claude Sonnet 5.5** para supervisor, especialista de acceso y revisor (enrutar y aplicar la política piden más
razonamiento); **Claude Haiku 5.5** para catálogo, clasificación, soporte y el guardrail semántico (~20 veces más barato por
token). Sin `temperature`; salidas con `output_config` (JSON Schema) y herramientas `strict`. Justificación en
[docs/ARQUITECTURA.md](docs/ARQUITECTURA.md#decisiones-de-diseño-y-su-justificación).

## Cómo correrlo

### Local, sin servicios externos (modo fake)

```bash
cp .env.example .env            # por defecto BACKEND_MODE=fake y LLM_MODE=fake: sin AWS ni llave de Anthropic
docker compose up --build       # qdrant, postgres, mcp_server, agent_api, chat_web → http://localhost:8081
```

O sin Docker, en Windows (crea antes un venv en cada servicio con `pip install -e ".[dev]"`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_local.ps1            # levanta los 3 servicios y corre el smoke
```

### Local contra los servicios reales

Con `.env` completo (AWS, Neon, Qdrant, Anthropic). El script carga `.env` en el proceso sin imprimir valores:

```powershell
powershell -File scripts\Invoke-WithEnv.ps1 powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_local.ps1 -Real -LlmReal
```

`-Serve` deja los servicios corriendo para probar en el navegador. Tests de cada servicio: `pytest` en su carpeta.

### Desplegar

- **AWS** (CDK, 5 stacks: almacenamiento, Glue, Athena, IAM, Lake Formation): [infra/aws/README.md](infra/aws/README.md).
  Verificación: `infra/aws/verify/verify_deploy.py` (168 chequeos).
- **GCP** (Cloud Build + Cloud Run + Secret Manager): [infra/gcp/README.md](infra/gcp/README.md).
  `$env:PROJECT_ID=...; $env:REGION="us-east4"; .\infra\gcp\deploy.ps1`.
- La confianza AWS ← GCP usa el ID único de la cuenta de servicio `steward-runtime` (contexto `googleAud` del CDK).

## Costos

| Servicio | Costo |
| --- | --- |
| Claude | **US$ 0,013 por caso** del golden (conversación de varios turnos); **~US$ 0,001 por columna** clasificada |
| Cloud Run | escala a cero; con tráfico de demo, dentro de la capa gratuita |
| AWS | Athena cobra por dato escaneado (tablas pequeñas: centavos); el resto, capa gratuita |
| Neon, Qdrant Cloud | planes gratuitos |

**Presupuesto en GCP**: 40 000 COP/mes (~US$ 10) para el proyecto, con alertas por correo al 50, 90 y 100 % (la cuenta
de facturación es en pesos colombianos). Controles: límite de 60 000 tokens por sesión, 20 llamadas MCP por minuto por usuario, evals con muestra y tope de gasto
(`--max-usd`). Las evals en modo fake (CI) no gastan tokens.

## Uso de IA

Qué hizo la IA (Claude Code, subagentes, Grok) y qué decidió el autor, incluidos los errores de la IA:
[docs/AI_USAGE.md](docs/AI_USAGE.md). Lecciones del proyecto: [docs/LECCIONES.md](docs/LECCIONES.md).

## Estructura

```
config/       política R01–R09, personas, patrones de guardrails   db/schema.sql   estado en Postgres
skills/       Agent Skills del dominio                             data/           semilla y catálogo ficticio
services/     mcp_server · agent_api · chat_web                    evals/          golden, columnas, recuperación, red team, carga
infra/aws     AWS CDK v2 (Python) + verificación                   infra/gcp       Cloud Build y despliegue a Cloud Run
scripts/      smokes, verificación real, limpieza de grants        docs/           arquitectura, demo, pruebas, IA, lecciones
.github/workflows   CI, Eval Gate, Model CI, integración, red team, deploy
```

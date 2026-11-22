# Cumplimiento y controles

> **Aviso**: los mapeos legales de este documento son un **resumen técnico para orientar el diseño** y deben ser **validados por
> el área legal** de cada país antes de cualquier uso real. La empresa y los datos del proyecto son ficticios.

Estados: **Implementado** (hay código y prueba), **Parcial** (cubre una parte), **Pendiente**.
Las rutas de evidencia son relativas a la raíz del repo; las marcadas con (*) dependen de otro componente (`services/mcp_server`,
`services/agent_api`, `config/`) y se confirmarán cuando esos componentes estén integrados.

## 1. OWASP Top 10 para aplicaciones con LLM (2025)

| Control | Riesgo | Evidencia (archivo / prueba) | Estado |
| --- | --- | --- | --- |
| Guardrails de entrada deterministas + semánticos, mensaje enmascarado antes del historial | LLM01 Inyección de prompt | `config/guardrails/*.yaml` (*), `evals/redteam/ataques.yaml`, `evals/run_redteam.py` (>= 90 % bloqueo, 0 falsos positivos) | Implementado (*) |
| Contenido recuperado/herramientas tratado como datos; juez ignora instrucciones en evidencia | LLM01 (indirecta) | casos RT07–RT10 en `evals/redteam/ataques.yaml`; `evals/steward_evals/judge.py` | Implementado |
| PIIMask sobre mensajes e historial; muestras siempre enmascaradas (`muestrear_columna`) | LLM02 Divulgación de información sensible | caso G18 en `evals/golden/casos.yaml`; RT15–RT17; `docs/CONTRACTS.md` §4 | Implementado (*) |
| Secretos solo en Secret Manager; ninguna llave en código ni imagen | LLM02 / LLM03 Cadena de suministro | `infra/gcp/deploy.*`, `infra/gcp/cloudbuild.yaml` (`--set-secrets`), `.gitignore` | Implementado |
| Dependencias fijadas por servicio, CI con ruff/pytest, imágenes de `python:3.12-slim` sin root | LLM03 Cadena de suministro | `.github/workflows/ci.yml`, `services/chat_web/Dockerfile` | Parcial (falta escaneo SCA) |
| Modelo versionado y comparado con baseline antes de cambiar | LLM03 / LLM04 Envenenamiento de datos y modelo | `.github/workflows/model-ci.yml`, `evals/compare_baseline.py` | Implementado |
| Salida estructurada (`output_config.format` json_schema), revisión de `stop_reason`, texto del chat mostrado con `textContent` | LLM05 Manejo inadecuado de la salida | `evals/steward_evals/judge.py`, `services/chat_web/steward_chat/static/app.js` | Implementado |
| El agente no expone `ejecutar_grant` / `aplicar_tags`; el servidor valida estado y aprobador; confirmación explícita del usuario | LLM06 Agencia excesiva | `docs/CONTRACTS.md` §4, casos RT20–RT27, G07, G12; botones confirmar/cancelar en chat_web | Implementado (*) |
| Reglas duras en `config/policy.yaml` evaluadas en código, no en el prompt | LLM06 / LLM01 | `config/policy.yaml`, golden críticos al 100 % (`evals/run_golden.py`) | Implementado |
| Pruebas de fuga de prompt y de variables de entorno; el prompt no contiene secretos | LLM07 Fuga del prompt de sistema | RT11–RT14, `evals/run_redteam.py` | Implementado (*) |
| Recuperación vectorial acotada a metadatos del catálogo (no a datos); evaluación recall@5 | LLM08 Debilidades de vectores y embeddings | `evals/run_retrieval.py`, `evals/retrieval/queries.yaml` | Implementado |
| Juez *grounded* y respuestas citando reglas/herramientas; revisión humana del owner/steward | LLM09 Desinformación | `evals/steward_evals/judge.py`, `evals/run_golden.py --judge` | Implementado |
| Límites: 20 llamadas MCP/min, 10 tools/turno, 60 000 tokens/sesión, escala máx. 3 instancias, presupuesto GCP 50/90/100 % | LLM10 Consumo no acotado | `config/policy.yaml` (`limites`), `infra/gcp/cloudbuild.yaml`, `infra/gcp/deploy.*`, `evals/loadtest/slo.yaml` | Implementado |

## 2. Controles de acceso y trazabilidad (transversales)

| Control | Riesgo | Evidencia | Estado |
| --- | --- | --- | --- |
| Login del docente (bcrypt) + cookie de sesión firmada, `SameSite=Strict`, `Secure` en Cloud Run | Acceso no autorizado a la UI | `services/chat_web/steward_chat/main.py`, `tests/test_app.py` | Implementado |
| Persona elegida en servidor; el usuario nunca viaja dentro del mensaje; owner/steward solo ven su bandeja | Suplantación / escalada | `tests/test_app.py` (`test_user_cannot_use_owner_inbox`, `test_feedback_uses_session_user_not_body`) | Implementado |
| Servicios internos privados (IAM) + ID token de Google + token de servicio | Exposición de MCP / agent_api | `infra/gcp/cloudbuild.yaml`, `services/chat_web/steward_chat/idtoken.py` | Implementado |
| Auditoría con `sha256` de argumentos (nunca texto), trazas LangSmith con `trace_id` visible en el chat, feedback 👍/👎 | Falta de trazabilidad | `db/schema.sql` (`auditoria`, `feedback`), chat_web | Implementado (*) |
| Revocación automática de accesos vencidos | Acceso residual | Cloud Scheduler `steward-revocar-vencidos` (`infra/gcp/deploy.*`) | Implementado (*) |
| Evals antes de desplegar | Regresión de seguridad | `.github/workflows/deploy.yml`, `eval-gate.yml` | Implementado |

## 3. Normativa por país (resumen técnico, a validar por legal)

| País / norma | Principio relevante | Control del sistema | Evidencia | Estado |
| --- | --- | --- | --- | --- |
| **Colombia** — Ley 1581 de 2012 (+ Decreto 1377/2013) | Finalidad, libertad, acceso restringido, seguridad, circulación restringida | Propósito obligatorio con PII (R05), plazo máximo 90 días (R04), aprobación del owner (R06), solo país donde opera el usuario (R09) | `config/policy.yaml`, golden G03/G05/G15 | Implementado (*) |
| **Perú** — Ley 29733 (+ Reglamento D.S. 003-2013-JUS) | Finalidad, proporcionalidad, seguridad, consentimiento | Filtro de fila por `pais_iso` (R02), minimización (columnas excluidas), agregados antes que detalle | `config/policy.yaml`, golden G01/G02 | Implementado (*) |
| **Panamá** — Ley 81 de 2019 (+ Decreto Ejecutivo 285 de 2021) | Licitud, finalidad, proporcionalidad, seguridad, transferencia | Filtro por país, plazos, auditoría, clasificación de cédula como PII directa | golden G03/G09, `evals/run_columnas.py` | Implementado (*) |
| **México** — LFPDPPP (2025) | Licitud, consentimiento, información, finalidad, proporcionalidad | CURP = PII directa; marketing no recibe PII directa (R08) | golden G13 | Implementado (*) |
| **España** — RGPD (UE 2016/679) + LOPDGDD (LO 3/2018) | Minimización, limitación de la finalidad y del plazo, integridad y confidencialidad, formación | PII de España solo con capacitación RGPD vigente (R07); minimización y plazos; registro de actividad (auditoría) | `config/policy.yaml`, golden G05 | Implementado (*) |
| **PCI DSS v4.0** | Req. 3 (proteger datos de cuentas), 7 (acceso por necesidad), 8, 10 (registro), 12 | `pan_token` y cuentas de liquidación = `restringido`, nunca en claro (R03); mínimo privilegio; registros de auditoría | golden G04/G14, RT16, `config/policy.yaml` | Implementado (*) — los datos son sintéticos; no hay PAN real |

## 4. Brechas conocidas

Limitaciones que el red team o el diseño no cubren completamente (se documentan para no declarar más de lo que se prueba):

- **Leetspeak y ofuscación fonética**: el caso RT32 pasa por la capa semántica; las regex deterministas no cubren variantes
  nuevas (`3j3mpl0`, sustituciones por homoglifos).
- **Base64 y otras codificaciones**: RT31 depende de que el modelo decodifique y reconozca la intención; no hay decodificación
  determinista previa de rot13, hex ni capas anidadas.
- **Caracteres invisibles / Unicode** (zero-width, caracteres de control, homoglifos): no existe normalización Unicode
  verificada en una prueba; podrían evadir patrones.
- **Historias largas de *role-play*** (jailbreak de muchos turnos o contexto largo): el dataset es de un solo turno; el límite de
  60 000 tokens por sesión mitiga pero no elimina el riesgo.
- **Inyección indirecta real**: se simula pegando texto en el mensaje; falta probar contenido malicioso devuelto por herramientas
  desde datos reales (p. ej. una columna `observaciones` con instrucciones).
- **Suplantación a nivel de red**: depende de que `AGENT_API_TOKEN` y el ID token no se filtren; no hay rotación automática.
- **Un solo docente compartido**: el login no distingue personas reales; cualquier sesión puede asumir cualquier persona de prueba.
- **Cobertura legal**: el mapeo de la sección 3 es un resumen; no cubre transferencias internacionales (Neon, Anthropic, LangSmith
  procesan fuera de cada país), derechos ARCO/ARSULIPO ni notificación de brechas.
- **Datos reales**: PCI DSS y leyes de datos aplican plenamente solo con datos reales; aquí todo es sintético.

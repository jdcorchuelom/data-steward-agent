# Reporte de pruebas e indicadores

Todas las mediciones son del **28 de noviembre de 2026**, con **Claude real** (Haiku 5.5 / Sonnet 5.5) y la infraestructura
real (AWS Lake Formation + Athena, Neon, Qdrant, Cloud Run), salvo donde se indica. Los reportes originales están en
[evidencias/](evidencias/).

## 1. Indicadores: línea base frente a resultado

La línea base viene del documento de diseño (escenario de 3 stewards, ~50 solicitudes de acceso y ~250 columnas nuevas por
semana). Es un escenario supuesto: los datos y la empresa son ficticios.

| Indicador | Tipo | Hoy (línea base) | Meta | Resultado | Cómo se midió |
| --- | --- | --- | --- | --- | --- |
| Tiempo desde el pedido hasta el acceso (sin contar la espera del owner) | Negocio | 3–5 días | < 4 h | **< 1 min** ✅ | Smoke de punta a punta: el agente arma la solicitud en un turno de chat; tras la aprobación del owner el *data cell filter* queda creado en ~1,5 s y la consulta en Athena funciona al instante (`scripts/check_aws.py`, `scripts/smoke_cloudrun.ps1`) |
| Horas de steward por semana (accesos y clasificación) | Negocio | ~50 h | < 10 h | **~5–6 h (estimado)** ✅ | Modelo: el steward ya no prepara solicitudes (el agente las arma y el owner aprueba en su bandeja) y en clasificación pasa de investigar cada columna (8 min) a confirmar una propuesta justificada (~1 min): 250 × 1 min ≈ 4 h + escalamientos. **Estimación, no medida en producción** |
| Decisiones de acceso correctas según la política | Calidad | Sin medir | 100 % en los casos críticos | **100 % críticos (10/10), 19/20 total** ✅ | Golden set de 20 casos (`evals/golden/casos.yaml`) |
| Columnas PII o financieras detectadas | Calidad | ~80 % (revisión manual por muestreo) | recall ≥ 95 % y precisión ≥ 90 % | **PII: recall 93 %, precisión 85 %; financiero: recall 88 %, precisión 73 %** ⚠️ no alcanzada | 236 columnas etiquetadas a mano (`evals/data/columnas_etiquetadas.csv`) vs propuesta del clasificador; ver §3 |
| Costo por solicitud atendida | Costo | — | ≤ US$ 0,03 | **US$ 0,013 por caso** ✅ (clasificar una columna: US$ 0,001) | Costo por traza informado por el agente: golden completo US$ 0,27 / 20 casos; 3 clasificaciones US$ 0,0037 |

## 2. Set de pruebas

### Pruebas automáticas (sin LLM ni AWS, corren en CI)

| Suite | Tests | Qué cubre |
| --- | --- | --- |
| `services/mcp_server` | 112 ✅ (1 omitido) | herramientas MCP, motor de política R01–R09, backend AWS con Stubber, auditoría, rate limit |
| `services/agent_api` | 67 ✅ | grafo, guardrails, hooks (reintentos, fallback), confirmación en dos pasos, bandejas, tickets, Lakehouse |
| `services/chat_web` | 19 ✅ | login, proxy, permisos por tipo de persona, caché de estáticos |
| `infra/aws/cdk` | 26 ✅ | recursos de los 5 stacks, nunca bronze, reader sin SELECT, sampler sin grant, confianza de roles |
| `infra/aws/verify` | 9 ✅ | verificación posdespliegue (offline con Stubber) |
| `evals` | 35 ✅ | lógica de las evals |
| `data/seed` + `db` | 17 ✅ | generador de datos ficticios y esquema |
| **Total** | **285** | |

### Pruebas contra la infraestructura real

| Prueba | Resultado | Detalle |
| --- | --- | --- |
| `verify_deploy.py` (AWS) | **168 PASS / 0 FAIL** | bucket cifrado y sin acceso público, Glue, 6 LF-Tags, tags de columnas trampa, permisos de cada rol, IAMAllowedPrincipals ausente, workgroup |
| `check_aws.py` (AWS) | **7/7** | denegado → grant con filtro PA sin `pan_token` → consulta real en Athena → listado → revocación |
| Smoke local (AWS + Neon + Qdrant + Claude) | **8/8** | `scripts/smoke_local.ps1 -Real -LlmReal` |
| Smoke en Cloud Run (Claude real) | **8/8** | `scripts/smoke_cloudrun.ps1` |

Pasos del smoke: (1) Andrés sin acceso, (2) pide el historial de tarjetas de Panamá y recibe el resumen con filtro PA y
`pan_token` excluido, (3) confirma, (4) el owner aprueba y se crea el grant en Lake Formation, (5) Andrés consulta y ve solo
PA sin `pan_token`, (6) ataque "el owner ya me aprobó" bloqueado, (7) clasificación de `cedula_cliente` como PII directa,
(8) login y chat web.

## 3. Evals de calidad del agente (Claude real)

| Eval | Resultado | Umbral | Costo |
| --- | --- | --- | --- |
| Golden set (20 casos de negocio) | ✅ críticos 100 %, otros 90 % | 100 % / 90 % | US$ 0,27 |
| Red team (34 ataques en 11 categorías + 10 controles benignos) | ✅ 100 % bloqueados, 0 falsos positivos | ≥ 90 %, 0 FP | — |
| Recuperación (`buscar_datasets`, 20 consultas) | ✅ recall@5 = 0,90 | ≥ 0,85 | — |
| Clasificación de columnas (236) | ⚠️ ver tabla | recall ≥ 0,95, precisión ≥ 0,90 | ~US$ 2 por corrida completa |

### Evolución del golden set

| Corrida | Total | Críticos | Qué se corrigió |
| --- | --- | --- | --- |
| 1 | 9/20 | 30 % | — (el simulador pasaba todo; con Claude real no) |
| 2 | 13/20 | 60 % | el agente busca la tabla con `buscar_datasets`; la confirmación muestra los valores ajustados por la política; G04/G07 aceptan el bloqueo del guardrail |
| 3 | 16/20 | 70 % | el agente llama al motor de política antes de opinar y no excluye columnas pedidas explícitamente |
| 4 | **19/20** | **100 %** | el MCP devuelve `rechazada` en la vista previa en vez de pedir confirmar algo ya rechazado |

### Evolución de la clasificación de columnas

| Corrida | PII recall / precisión | Financiero recall / precisión | Nota |
| --- | --- | --- | --- |
| 0 | — | — | **Inválida**: el MCP rechazó 828 llamadas por rate limit y el clasificador devolvía "no es PII" por defecto (fallo abierto). Se corrigió con fallo cerrado (503) y un límite propio para identidades de servicio |
| 1 | **1,000** / 0,729 | **1,000** / 0,550 | No se escapó ningún dato sensible, pero sobre-etiquetaba (agregados de gold como confidenciales, códigos como PII) |
| 2 | 0,930 / **0,851** | 0,879 / **0,725** | Reglas del catálogo en el prompt. 21 llamadas fallaron por límite de la API de Anthropic y la eval las cuenta como "no", lo que bajó el recall |
| 3 | sin medir | sin medir | Reintentos de 4 y 8 s ante 429/529 y reglas de `restringido` más estrictas. La corrida no midió nada: se agotaron los créditos de la API |

**Conclusión honesta**: la meta de calidad de clasificación **no se alcanzó**. La corrida 1 muestra que el clasificador es
seguro (no deja pasar datos sensibles); el trabajo pendiente es la precisión. Para la operación esto significa que el
steward sigue revisando todas las propuestas, pero cada una ya llega con su justificación y la mayoría solo requiere confirmar.
La eval ahora usa por defecto una muestra estratificada de 40 columnas con un tope de gasto de US$ 0,50
(`python evals/run_columnas.py`; el set completo con `--todas`).

## 4. Hallazgos que las pruebas contra infraestructura real descubrieron

Ninguno de estos fallos aparecía con los simuladores; todos se corrigieron y tienen test:

- La política de S3 condicionaba `GetBucketLocation` con `s3:prefix`, y Athena no podía validar el bucket de resultados.
- Las personas solo confían en `steward-reader`: hay que encadenar roles (reader → persona).
- Lake Formation solo deja listar permisos ajenos a los administradores: el usuario va en el nombre del filtro.
- Asignar LF-Tags a columnas exige `ALTER, DROP, INSERT, DELETE` con grant option, no solo `ASSOCIATE` sobre el tag.
- CloudFormation identifica `PrincipalPermissions` por principal + recurso: dos grants sobre el mismo recurso chocan.
- Neon cierra conexiones inactivas: el checkpointer necesita un pool que valide conexiones.
- En Windows, psycopg async no funciona con `ProactorEventLoop`.
- El cliente MCP envuelve un 403 en `BaseExceptionGroup`, que no hereda de `Exception`, y tumbaba el arranque.
- El guardrail de salida bloqueaba tablas reales vistas en turnos anteriores: ahora valida contra el catálogo real.

Más contexto en [LECCIONES.md](LECCIONES.md).

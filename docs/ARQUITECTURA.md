# Arquitectura

Data Steward Agent atiende **solicitudes de acceso a datos** y **clasifica columnas con PII y datos financieros** sobre
un lakehouse real en AWS. Principio que guía todo el diseño:

> **El LLM propone, el código decide, un humano aprueba y otro rol ejecuta.**

## Componentes y flujo de datos

![Diagrama de arquitectura](img/arquitectura.png)

Imagen generada por código ([infra/diagramas/arquitectura.py](../infra/diagramas/arquitectura.py)); versión vectorial en
[img/arquitectura.svg](img/arquitectura.svg). Abajo, el mismo flujo en Mermaid.

```mermaid
flowchart LR
    U["Navegador<br/>(docente / personas)"] -->|HTTPS + login| CW

    subgraph GCP["Google Cloud · us-east4"]
        CW["chat_web<br/>Cloud Run público<br/>FastAPI + HTML/JS"]
        AG["agent_api<br/>Cloud Run privado<br/>LangGraph + Anthropic SDK"]
        MCP["mcp_server<br/>Cloud Run privado<br/>FastMCP · 9 herramientas"]
        SM[("Secret Manager")]
        SCH["Cloud Scheduler<br/>revoca vencidos 3 a. m."]
    end

    CW -->|"ID token Google + X-Service-Token<br/>SSE"| AG
    AG -->|"MCP Streamable HTTP<br/>ID token Google"| MCP
    AG -->|Haiku 5.5 / Sonnet 5.5| CL["Anthropic API"]
    AG --> NEON[("Neon Postgres<br/>auditoría · historial ·<br/>checkpoints · tickets")]
    MCP --> NEON
    MCP --> QD[("Qdrant Cloud<br/>búsqueda híbrida")]
    SCH --> MCP
    SM -.-> CW & AG & MCP

    subgraph AWS["AWS sandbox · us-east-1 (CDK)"]
        STS["STS<br/>AssumeRoleWithWebIdentity"]
        LF["Lake Formation<br/>LF-Tags · data cell filters"]
        GL["Glue Data Catalog<br/>19 bases · 34 tablas"]
        ATH["Athena<br/>wg_governance"]
        S3[("S3<br/>Parquet silver/gold/bronze")]
    end

    MCP -->|"token de Google → credenciales temporales"| STS
    STS --> LF & GL & ATH
    ATH --> S3
```

### Dentro de `agent_api` (grafo LangGraph)

```mermaid
flowchart LR
    IN["mensaje"] --> G1["Guardrail de entrada<br/>1 patrones · 2 PII · 3 semántico (Haiku)"]
    G1 -->|bloquea| OUT
    G1 --> SUP["Supervisor (Sonnet)<br/>elige especialista"]
    SUP --> CAT["catálogo (Haiku)"] & ACC["acceso (Sonnet)"] & CLA["clasificador (Haiku)"] & SOP["soporte (Haiku)"]
    CAT & CLA --> REV["Revisor<br/>(Sonnet; Haiku en clasificación por lote)"]
    ACC & SOP & REV --> G2["Guardrail de salida<br/>tablas reales · reglas reales · canary · PII"]
    G2 --> OUT["respuesta SSE<br/>+ traza + costo"]
```

Cada turno es una traza de LangSmith con id = `trace_id` (el que muestra el chat), con un paso por nodo del grafo, por
llamada a Claude y por herramienta MCP.

Hooks en cada llamada al modelo: Logging, TokenBudget (60 000 tokens por sesión), PIIMask (Presidio + reconocedores
LATAM), SafetyGuard (prohíbe "ya tienes acceso"), PromptCache y Retry+Fallback (Sonnet → Haiku → respuesta estática con ticket).

## Flujos principales

**Acceso a datos.** El usuario pide en el chat → el especialista de acceso busca la tabla y llama `crear_solicitud` en
vista previa → **el motor de política (código, `config/policy.yaml` R01–R09) decide**: rechaza citando la regla, o ajusta
(filtro por país R02, excluye columnas restringidas R03, recorta el plazo R04) → el usuario confirma → queda
`pendiente_owner` → **el owner aprueba en su bandeja** → el rol `steward-grant-executor` crea un *data cell filter* real en
Lake Formation → el usuario consulta en Athena con su rol `persona-<id>` y solo ve sus filas y columnas.

**Clasificación de columnas.** El pipeline (identidad `svc_clasificador`) llama `/v1/clasificar` cuando llega una columna
nueva → el clasificador muestrea 50 valores con el rol `steward-sampler` (enmascarados) → propone `pii` / `fin_sensible`
con confianza y justificación → **el steward aprueba, ajusta o rechaza** → el executor aplica los LF-Tags en Lake Formation.

## Decisiones de diseño y su justificación

| Decisión | Alternativa descartada | Por qué |
| --- | --- | --- |
| La política la aplica **código determinista** (motor en el MCP) y el LLM solo la explica | Reglas en el prompt | Un prompt se puede manipular; el código no. Las evals miden que el agente llame al código en vez de decidir solo |
| **Humano en el circuito** para todo grant y todo tag; el agente no tiene `ejecutar_grant` ni `aplicar_tags` | Aprobación automática por confianza | Son acciones irreversibles en datos de clientes; la guía pide aprobación humana en pasos de riesgo |
| **Multiagente**: supervisor + 4 especialistas con herramientas filtradas | Un solo agente con todas las herramientas | Menos herramientas por agente = menos errores y menos superficie de abuso (el de catálogo no puede crear solicitudes) |
| **Claude Haiku 5.5** para catálogo, soporte, guardrail semántico y clasificación; **Sonnet 5.5** para supervisor, acceso y revisor | Un solo modelo | Haiku cuesta ~20x menos por token y basta para buscar y clasificar; enrutar bien, aplicar la política y revisar rinden más con Sonnet. La clasificación por lote usa Haiku también como revisor. Medido: clasificar una columna ≈ US$0,001; un caso del golden ≈ US$0,013 |
| Permisos por **expresiones de LF-Tags** + **data cell filters** | Grants tabla por tabla | Escala con el catálogo; una columna nueva hereda la protección de su tag |
| Roles separados: `reader` (solo DESCRIBE), `sampler` (SELECT silver/gold, sin grant), `grant-executor` (otorga), `persona-*` | Un rol con todo | Mínimo privilegio; el reader no puede leer datos, el executor no puede leer datos (sin `GetDataAccess`) ni tocar bronze |
| **Cloud Run → AWS sin llaves**: token de identidad de Google cambiado por credenciales temporales (`AssumeRoleWithWebIdentity`) | Access keys de AWS en Secret Manager | No hay secretos de AWS que filtrar ni rotar; la confianza se limita al ID único de la cuenta de servicio |
| `mcp_server` y `agent_api` **privados** (IAM de Cloud Run); solo `chat_web` público con login | Todo público con API key | Un agente abierto gasta crédito; IAM verifica cada llamada entre servicios |
| **MCP** como frontera entre el agente y los datos | Herramientas como funciones dentro del agente | El servidor MCP es el único dueño del estado, la política y la auditoría; otro cliente MCP podría reutilizarlo |
| **Qdrant** con búsqueda híbrida (denso multilingüe + BM25) | Solo embeddings | Los nombres de columnas son siglas (`ruc`, `mdr`, `pan`): BM25 las encuentra, el denso entiende "pagos con tarjeta". Medido: recall@5 = 0,90 |
| **Neon Postgres** para auditoría, historial, checkpoints de LangGraph y tickets | Memoria del proceso | Cloud Run escala a cero; el estado debe sobrevivir. Pool de conexiones porque Neon cierra las inactivas |
| **Fallo cerrado** en guardrails y clasificación | Fallo abierto | Si el clasificador no concluye responde 503; nunca asume "no es PII" |
| Infraestructura AWS en **CDK** (Python) y GCP en Cloud Build | Consola a mano | Reproducible, revisable en PR y con tests (`infra/aws/cdk/tests`) |

## Seguridad en capas

1. **Entrada**: patrones deterministas (inyección, aprobación falsa, exfiltración), PII (Presidio con cédulas CO/PA, DNI PE,
   CURP MX, NIF ES, tarjetas, IBAN) y guardrail semántico con Haiku.
2. **Herramientas**: el usuario lo fija el sistema, no el modelo (`usuario` no es argumento de las herramientas); límite de
   llamadas por minuto (20 por usuario, 120 por servicio) y 10 herramientas por turno; los datos de herramientas se tratan
   como datos (detección de instrucciones en datos del catálogo).
3. **Salida**: las tablas y reglas citadas deben existir; canary token; PII enmascarada.
4. **AWS**: Lake Formation es la última barrera: aunque todo lo anterior fallara, un rol `persona-*` solo ve lo que su
   data cell filter permite.

Detalle de controles frente a OWASP LLM Top 10 y leyes de cada país: [COMPLIANCE.md](COMPLIANCE.md).
Contratos (variables, herramientas MCP, endpoints, esquema): [CONTRACTS.md](CONTRACTS.md).

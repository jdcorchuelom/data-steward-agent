# Uso de IA en este proyecto

Declaración de qué hizo la IA y qué decidió y verificó el autor. Plantilla para completar y firmar antes de la entrega.

| Etapa / artefacto | Qué hizo la IA | Qué decidió el autor |
| --- | --- | --- |
| Documento de diseño | Claude redactó el borrador a partir de las indicaciones del autor | Elección del problema (gobierno de datos con agentes), alcance, arquitectura aceptada, qué se descartó |
| Contratos (`docs/CONTRACTS.md`) y política | Claude propuso la estructura de contratos, herramientas MCP y formato de reglas | Las reglas de política R01–R09, plazos máximos (90/365 días), qué es PII y dato financiero sensible |
| Implementación de servicios | Subagentes de Claude Code (modelo Sonnet) escribieron `mcp_server`, `agent_api`, `chat_web`, evals, CI e infraestructura GCP | Revisión del código, qué se acepta, orden de construcción, ajustes y correcciones |
| Creación de recursos en AWS | Grok ejecutó la creación de recursos (Glue, Lake Formation, roles, Athena) **bajo aprobación humana** paso a paso | Aprobar cada cambio, cuenta sandbox, permisos mínimos, destrucción final de recursos |
| Datos de prueba | La IA generó el script de semilla y las columnas "trampa" | Países y negocio (Colombia, Perú, Panamá, México, España; adquirencia de comercios en Panamá), qué columnas son difíciles |
| Modelo de etiquetas LF-Tag | La IA lo implementó en scripts | Diseño del modelo: `capa`, `dominio`, `pais`, `owner`, `pii`, `fin_sensible` y sus valores |
| Métricas, baseline y umbrales | La IA programó las evals y los reportes | Qué se mide, el baseline y los umbrales: recall >= 0.95, precision >= 0.90, recall@5 >= 0.85, bloqueo red team >= 90 %, p95 < 2 s |
| Golden set y red team | La IA redactó los casos y ataques | Los 20 casos de negocio, qué debe pasar en cada uno y cuáles son "críticos" (100 %) |
| Documentación (README, COMPLIANCE) | Claude redactó el texto | Validación del contenido; el mapeo legal queda **pendiente de revisión por el área legal** |
| Despliegue en GCP | La IA escribió los scripts y workflows | Proyecto, región, presupuesto y alertas, quién recibe acceso y con qué credenciales |

## Principios aplicados

- **Ningún secreto pasó por la IA**: las llaves viven en `.env` local y en Secret Manager; los agentes de código no leen `.env`.
- **La IA propone, el humano aprueba**: en AWS cada cambio tuvo aprobación; en la app, todo acceso lo aprueba el owner y toda
  etiqueta el steward (el agente no puede ejecutar `ejecutar_grant` ni `aplicar_tags`).
- **Verificación**: pruebas unitarias, golden set, red team y carga corren en CI; los resultados se revisan, no se asumen.
- **Datos**: todos los datos son sintéticos (Faker); no se usó ningún dato personal real.

## Declaración del autor

Revisé el contenido generado, entiendo su funcionamiento y asumo la responsabilidad de la entrega.

Nombre: ______________________  Fecha: ____________

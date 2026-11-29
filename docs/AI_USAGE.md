# Uso de IA en este proyecto

Qué hizo la IA y qué decidió y verificó el autor. Herramientas usadas:

- **Claude Code (Claude Opus)**: asistente principal. Diseño, contratos, orquestación del trabajo, revisión del código,
  integración, depuración contra la infraestructura real, evals y documentación.
- **Subagentes de Claude Code (Sonnet)**: escribieron la primera versión de `mcp_server`, `agent_api`, `chat_web`, las evals,
  los workflows de CI y la infraestructura de GCP a partir de los contratos.
- **Grok (CLI)**: escribió la app de AWS CDK y la verificación posdespliegue, y ejecutó todos los despliegues en AWS.
  Por decisión del autor, Grok empezó **sin autoaprobación** (cada comando contra AWS se aprobó a mano); en sesiones
  posteriores se usó su modo de autoaprobación, pero las tareas exigían mostrar el `cdk diff` y pedir confirmación antes de
  cada despliegue, y así se hizo.
- **Claude (Haiku 5.5 / Sonnet 5.5)**: es el modelo que usa la propia solución en producción.

## Qué hizo la IA y qué decidió el autor

| Etapa | Qué hizo la IA | Qué decidió el autor |
| --- | --- | --- |
| Problema | Propuso ideas a partir del material del curso | Eligió gobierno de datos en un lakehouse multinacional real, no simulado; países (CO, PE, PA, MX, ES) y negocios (retail, tarjeta propia, adquirencia) |
| Línea base | Armó el modelo de horas | Aportó las cifras del escenario: 3 stewards, ~50 solicitudes y ~250 columnas nuevas por semana, ~2 M transacciones/día, ~40 000 comercios |
| Diseño | Redactó el documento de diseño, los contratos y las reglas | Modelo de LF-Tags (`capa`, `dominio`, `pais`, `owner`, `pii`, `fin_sensible`), filtros por país, capas silver/gold, reglas R01–R09 |
| Modelos y stack | Comparó opciones | Claude en vez de OpenAI, Qdrant, Neon, el stack del docente (LangSmith, Promptfoo, Presidio, Locust); "no todo tiene que ser GCP" |
| Implementación | Escribió el código de los tres servicios, las evals y los tests | Revisó, pidió cambios y aceptó |
| AWS | Grok escribió el CDK y desplegó; Claude Code corrigió los fallos de IAM y Lake Formation | Infraestructura como código (CDK), cuenta sandbox, aprobar cada comando, cambios de permisos |
| GCP | Escribió los scripts de Cloud Build y despliegue y los ejecutó | Proyecto, habilitar facturación, clave del docente (solo su hash está en Secret Manager) |
| Funcionalidad | Construyó lo pedido | Pidió la vista de tickets, la pestaña Lakehouse para el docente (sin consola AWS) y un guion de demo coherente para el steward |
| Evals | Programó y corrió las evals, encontró las causas de los fallos | Detuvo el gasto: pidió muestras pequeñas para la demo en vez de corridas completas |
| Documentación | Redactó README y docs | Revisión del contenido |

## Errores de la IA (y cómo se corrigieron)

La transparencia también incluye lo que salió mal:

- **Estimación de costo**: estimó ~US$ 1,5 por corrida de la eval de columnas sin medir una columna primero; costó
  ~US$ 2–2,5 y la repitió varias veces hasta agotar los créditos de la API. Corrección: muestra estratificada de 40
  columnas, tope de gasto por corrida y confirmación del autor antes de cada corrida con costo.
- **Diagnósticos contra la infraestructura real**: varias rondas de despliegue fallaron por errores de la IA (contexto de
  Docker equivocado, un YAML inválido, un BOM en un `pyproject.toml`, un grant de Lake Formation que chocaba en
  CloudFormation). Cada uno se corrigió con test.
- **Expectativas del golden set** escritas contra el simulador; se corrigieron dejando el motivo en el archivo, sin bajar
  ningún umbral.
- **Respuestas en inglés** por un tiempo, cuando el autor trabaja en español.

## Principios aplicados

- **Ningún secreto pasó por la IA**: las llaves viven en `.env` local (que la IA nunca abrió) y en Secret Manager. Los scripts
  cargan `.env` en el proceso sin imprimir valores (`scripts/Invoke-WithEnv.ps1`).
- **La IA propone, el humano aprueba**: en AWS cada cambio tuvo aprobación; en la app, todo acceso lo aprueba el owner y toda
  etiqueta el steward (el agente no tiene `ejecutar_grant` ni `aplicar_tags`).
- **Verificación**: 285 tests automáticos, verificación de AWS (168 chequeos), smokes contra la infraestructura real y
  evals con el modelo real. Los resultados se reportan tal como salieron, incluida la meta no alcanzada
  ([REPORTE_PRUEBAS.md](REPORTE_PRUEBAS.md)).
- **Datos**: todos sintéticos (Faker); ningún dato personal real.

## Declaración del autor

Revisé el contenido generado, entiendo su funcionamiento y asumo la responsabilidad de la entrega.

Nombre: ______________________  Fecha: ____________

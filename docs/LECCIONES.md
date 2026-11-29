# Lecciones aprendidas

## 1. Los simuladores no prueban la integración

El proyecto tenía modos `fake` (LLM simulado, catálogo en memoria) para CI, y con ellos **todo pasaba**: el smoke 8/8 y el
golden 20/20. Contra la infraestructura real aparecieron más de 15 fallos que ningún test detectaba. Los más instructivos:

| Capa | Fallo | Por qué no se veía antes |
| --- | --- | --- |
| AWS IAM | `GetBucketLocation` con condición `s3:prefix`: Athena no validaba el bucket | Los tests de CDK verifican el template, no el efecto de una condición en IAM |
| AWS Lake Formation | Solo los administradores pueden listar permisos de otro principal | El backend falso no tiene esa restricción |
| AWS Lake Formation | Asignar LF-Tags a columnas exige `ALTER, DROP, INSERT, DELETE` con grant, no solo `ASSOCIATE` | Nadie había aprobado una propuesta de tags contra AWS |
| CloudFormation | `PrincipalPermissions` se identifica por principal + recurso: un segundo grant igual falla con `AlreadyExists`, y reemplazarlo exige dos despliegues | El synth es válido; el choque solo ocurre al desplegar |
| Neon | Cierra conexiones inactivas; el checkpointer de LangGraph usaba una conexión fija | Los tests usan memoria; el smoke corre justo después de arrancar |
| Cloud Run | El agente se conectaba al MCP al arrancar y el permiso de invocación aún no se propagaba | Localmente no hay IAM entre servicios |
| Cliente MCP | Un 403 llega como `BaseExceptionGroup` (no hereda de `Exception`) y tumbaba el proceso | El MCP falso nunca falla |
| Windows | psycopg async no funciona con `ProactorEventLoop` | En Linux (Cloud Run) no ocurre |

**Lección**: los simuladores sirven para CI rápido y barato, pero cada integración real necesita al menos una prueba de
punta a punta contra el servicio real (`scripts/check_aws.py`, `smoke_local.ps1 -Real`, `smoke_cloudrun.ps1`).

## 2. El modelo real se comporta distinto del simulado

Con Claude real el golden bajó de 20/20 a 9/20. No era que el modelo fuera peor: era **más "prudente"** que el diseño.
Rechazaba solicitudes por su cuenta en vez de llamar al motor de política, pedía datos que tenían un valor por defecto, y
excluía columnas que el usuario había pedido explícitamente. La solución fue reforzar en el prompt el principio del diseño
("la política la decide el código") y darle al agente la herramienta de búsqueda que le faltaba. Cuatro corridas llevaron
el golden a 19/20 con los casos críticos al 100 %.

También aparecieron **expectativas mal calibradas** en el propio golden (escritas contra el MCP simulado): por ejemplo,
esperaba que R03 rechazara una solicitud, cuando el motor real excluye la columna. Se corrigieron documentando el motivo
en el archivo; no se relajó ningún umbral.

## 3. Una eval puede medir otra cosa

La primera eval de clasificación dio recall de 0,43. No medía al clasificador sino al **rate limiter**: el MCP rechazó 828
llamadas y, sin conclusión, el agente respondía "no es PII" con confianza 0. Ese era además un **fallo abierto** peligroso:
un pipeline real habría tratado una cédula como dato no personal. Antes de ajustar prompts hay que mirar *por qué* falla
cada caso (la auditoría en Neon lo mostró).

## 4. Fallar cerrado

Tres veces el diseño falló abierto sin que se notara: el clasificador sin conclusión (devolvía "no"), la aprobación de tags
que quedaba a medias y el guardrail que no reconocía "DESCRIBE sin SELECT" como denegación. La regla quedó: ante la duda,
negar y avisar (503 con `Retry-After`, auditoría y reintento posible).

## 5. Controlar el gasto antes de medir

Las evals completas con el modelo real **agotaron los créditos de la API**: la estimación de costo (~US$ 1,5 por corrida de
columnas) se hizo sin medir una columna primero, y la real fue ~US$ 2–2,5, repetida varias veces. Para una demo bastaba una
muestra. Quedaron como regla: medir el costo con pocos casos antes de lanzar un lote, usar muestras estratificadas, poner
un tope de gasto por corrida (`--max-usd`) y usar el modelo barato donde alcanza (la revisión de la clasificación pasó de
Sonnet a Haiku). Ahora clasificar una columna cuesta ~US$ 0,001.

## 6. Seguridad por capas, verificada con datos reales

Lake Formation es la última barrera: aunque los guardrails fallaran, un rol `persona-*` solo ve lo que su *data cell
filter* permite. La pestaña **Lakehouse** de la app existe para mostrar eso a quien no tiene acceso a la consola de AWS: la
misma consulta en Athena devuelve AccessDenied antes de la aprobación y solo las filas permitidas después.

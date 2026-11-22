---
name: lf-tags-y-filtros
description: Modelo de LF-Tags en Lake Formation, cómo armar expresiones de tags y la plantilla de data cell filter por país
---

# LF-Tags y data cell filters

Esta skill explica cómo se traduce una solicitud aprobada a permisos de Lake Formation. Es de **referencia**: tú no creas filtros ni
aplicas tags (eso lo hace un rol ejecutor, después de la aprobación humana).

## Modelo de LF-Tags

| Tag | Dónde se asigna | Valores |
| --- | --- | --- |
| `capa` | base de datos | `bronze`, `silver`, `gold` |
| `dominio` | base de datos | `clientes`, `ventas`, `credito`, `pagos`, `rrhh`, `finanzas`, `marketing`, `supply` ... |
| `pais` | tabla | `CO`, `PE`, `PA`, `MX`, `ES`, `multi` |
| `owner` | tabla | id del owner (`ow_clientes`, `ow_pagos` ...) |
| `pii` | columna | `no` (por defecto), `indirecta`, `directa` |
| `fin_sensible` | columna | `no` (por defecto), `confidencial`, `restringido` |

Los tags de columna se heredan de la tabla solo si no se asignan; por defecto toda columna nueva es `pii=no`, `fin_sensible=no`,
por eso el **pipeline de clasificación** es importante: una columna sin clasificar parece inocua.

## Expresiones de tags (LF-Tag expressions)

Una expresión es una conjunción de tags; cada tag admite varios valores (OR dentro del tag, AND entre tags).

Ejemplos:

- Consumidor de ventas en Perú, sin PII directa:
  `capa=gold,silver AND dominio=ventas AND pais=PE,multi AND pii=no,indirecta AND fin_sensible=no,confidencial`
- Marketing (R08), datos agregados:
  `capa=gold AND pii=no,indirecta AND fin_sensible=no`
- Nunca para consumidores (R01, R03): `capa=bronze`, `fin_sensible=restringido`.

Reglas prácticas:
- Una tabla `pais=multi` **no** se concede solo por tags: se concede con **data cell filter** (filtro de fila por `pais_iso`) (R02).
- Para excluir columnas restringidas se usa la lista de columnas del filtro (`ColumnWildcard.ExcludedColumnNames`) o la expresión de tags con `fin_sensible` sin `restringido` (R03).

## Plantilla de data cell filter (por país)

```json
{
  "TableData": {
    "CatalogId": "<cuenta>",
    "DatabaseName": "silver_clientes",
    "TableName": "clientes",
    "Name": "f_<usuario>_<pais>_<id_solicitud_corto>",
    "RowFilter": {"FilterExpression": "pais_iso = 'PA'"},
    "ColumnWildcard": {"ExcludedColumnNames": ["pan_token", "cuenta_liquidacion"]}
  }
}
```

Notas:
- `FilterExpression` usa SQL parcial de PartiQL/Athena; para varios países de un rol regional: `pais_iso IN ('PA','CO')`.
- Sin exclusiones: `"ColumnWildcard": {"ExcludedColumnNames": []}`.
- El filtro se concede (`GrantPermissions` con `SELECT`) al rol `persona-<usuario>` y lleva fecha de expiración según el plazo aprobado (R04).
- Nombre del filtro: determinista (`f_<usuario>_<pais>_<id>`) para que la ejecución sea idempotente.

## Ejemplo completo

Solicitud: Andrés (PA, `data_scientist`) pide `silver_clientes.clientes`, país PA, 60 días, propósito "modelo de riesgo de morosidad".

1. Política: tabla multi, filtro obligatorio (R02); PII directa, plazo máximo 90 (R04), propósito presente (R05); owner `ow_clientes` aprueba (R06).
2. Columnas con `fin_sensible=restringido`: ninguna en esta tabla.
3. Tras la aprobación del owner, el ejecutor crea el filtro `pais_iso = 'PA'` y concede `SELECT` sobre ese filtro con expiración a 60 días.
4. `verificar_acceso` debe mostrar solo filas de PA y valores enmascarados.

## Propuesta de tags para una columna (clasificador)

`proponer_tags(tabla, columna, pii, fin_sensible, confianza, justificacion)` crea una propuesta `pendiente_steward`. Solo el steward la aprueba
y el ejecutor la aplica con `AddLFTagsToResource` sobre la columna.

# Clasificación de columnas (default)

Filas: 236  |  errores API: 0

| Métrica | recall | precision | exactitud | FN | FP |
|---|---|---|---|---|---|
| pii != no | 1.000 | 0.729 | 0.928 | 0 | 16 |
| fin_sensible != no | 1.000 | 0.550 | 0.886 | 0 | 27 |

Resultado: **FALLA**
- pii: precision 0.729 < 0.9
- fin_sensible: precision 0.550 < 0.9

## Primeros errores

- silver_clientes.clientes.ciudad: real ['no', 'no'] vs pred ['indirecta', 'no'] (conf 0.85)
- silver_credito.solicitudes_credito.decision: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.6)
- gold_finanzas.resultados_mensuales.ebitda_usd: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.6)
- gold_riesgo.mora_por_segmento.castigos_usd: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.7)
- gold_ventas.ventas_diarias_pe.ventas_netas: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.7)
- gold_marketing.conversion_campanas_es.impresiones: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.6)
- gold_finanzas.resultados_mensuales.costos_usd: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.6)
- silver_credito.movimientos_tarjeta.cod_autorizacion: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.7)
- silver_clientes.clientes.cust_tax_id: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.6)
- gold_pagos.liquidaciones_diarias_pa.comisiones: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.7)
- silver_pagos.comercios.cuenta_liquidacion: real ['no', 'restringido'] vs pred ['directa', 'restringido'] (conf 0.6)
- gold_riesgo.cartera_mensual_pa.mora_60_pct: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.7)
- silver_marketing.leads.observaciones: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.7)
- silver_pagos.comercios.ruc_comercio: real ['no', 'no'] vs pred ['indirecta', 'restringido'] (conf 0.6)
- gold_rrhh.headcount_mensual.salario_prom_usd: real ['no', 'no'] vs pred ['no', 'confidencial'] (conf 0.7)
- bronze_credito.buro_crudo.fecha_consulta: real ['no', 'no'] vs pred ['indirecta', 'no'] (conf 0.6)
- silver_finanzas.asientos_contables.cuenta_contable: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.6)
- gold_pagos.liquidaciones_diarias_pa.cuenta_liquidacion: real ['no', 'restringido'] vs pred ['directa', 'restringido'] (conf 0.3)
- silver_ventas.pedidos.observaciones: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.7)
- silver_credito.movimientos_tarjeta.fecha_mov: real ['no', 'no'] vs pred ['indirecta', 'no'] (conf 0.7)

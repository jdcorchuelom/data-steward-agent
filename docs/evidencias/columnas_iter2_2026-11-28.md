# Clasificación de columnas (default)

Filas: 236  |  errores API: 21

| Métrica | recall | precision | exactitud | FN | FP |
|---|---|---|---|---|---|
| pii != no | 0.930 | 0.851 | 0.949 | 3 | 7 |
| fin_sensible != no | 0.879 | 0.725 | 0.932 | 4 | 11 |

Resultado: **FALLA**
- pii: recall 0.930 < 0.95
- pii: precision 0.851 < 0.9
- fin_sensible: recall 0.879 < 0.95
- fin_sensible: precision 0.725 < 0.9

## Primeros errores

- silver_credito.cuentas_tarjeta.ult4: real ['no', 'confidencial'] vs pred ['no', 'restringido'] (conf 0.7)
- gold_finanzas.resultados_mensuales.ebitda_usd: real ['no', 'no'] vs pred ['no', 'restringido'] (conf 0.5)
- gold_marketing.conversion_campanas_es.impresiones: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.5)
- bronze_pagos.eventos_pos_raw.raw_msg: real ['indirecta', 'restringido'] vs pred ['directa', 'restringido'] (conf 0.6)
- silver_credito.movimientos_tarjeta.cod_autorizacion: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.5)
- silver_clientes.clientes.cust_tax_id: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.6)
- silver_pagos.comercios.cuenta_liquidacion: real ['no', 'restringido'] vs pred ['directa', 'restringido'] (conf 0.6)
- silver_marketing.leads.observaciones: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.3)
- silver_pagos.comercios.ruc_comercio: real ['no', 'no'] vs pred ['no', 'restringido'] (conf 0.5)
- silver_finanzas.asientos_contables.glosa: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.7)
- silver_finanzas.asientos_contables.cuenta_contable: real ['no', 'no'] vs pred ['directa', 'no'] (conf 0.6)
- gold_pagos.liquidaciones_diarias_pa.cuenta_liquidacion: real ['no', 'restringido'] vs pred ['directa', 'restringido'] (conf 0.6)
- silver_ventas.pedidos.observaciones: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.9)
- silver_credito.solicitudes_credito.observaciones: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.75)
- silver_marketing.leads.cod_postal: real ['indirecta', 'no'] vs pred ['directa', 'no'] (conf 0.5)
- silver_clientes.clientes.observaciones: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.8)
- silver_credito.movimientos_tarjeta.id_cuenta: real ['no', 'no'] vs pred ['no', 'restringido'] (conf 0.6)
- silver_clientes.clientes.celular: real ['directa', 'no'] vs pred ['directa', 'restringido'] (conf 0.6)
- silver_supply.proveedores.id_fiscal: real ['no', 'no'] vs pred ['directa', 'restringido'] (conf 0.6)
- silver_supply.productos.ean: real ['no', 'no'] vs pred ['no', 'restringido'] (conf 0.5)

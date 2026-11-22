# data/seed: generador de datos ficticios de Grupo Altamar

```powershell
cd "D:\MSI_D\Cursos\AI Solutions Architect\data-steward-agent"
.\.venv-data\Scripts\python.exe -m data.seed.generate            # parquet + catalog.json + CSV
.\.venv-data\Scripts\python.exe -m data.seed.generate --no-parquet
.\.venv-data\Scripts\python.exe -m pytest data/seed/tests -q
```

Semilla fija (`SEED` en `generate.py`): dos corridas dan el mismo catálogo y CSV (el test lo verifica contra el catálogo versionado).
Si cambias `specs.py`, regenera y versiona `data/catalog/catalog.json` y `evals/data/columnas_etiquetadas.csv`.

* `specs.py`: definición declarativa de 34 tablas (3 bronze, 20 silver, 11 gold; 19 bases) y de los casos difíciles extra del CSV.
* `generate.py`: generadores de valores (documentos CO/PE/PA/MX/ES, teléfonos, CURP, NIF, tokens de PAN...), parquet (pyarrow), catálogo y CSV.
* Salida Parquet: `data/seed/output/<capa>/<dominio>/<tabla>/part-0000.parquet` (ignorado por git), 1.000-5.000 filas por tabla.
* Tablas `multi` tienen `pais_iso` (CO 28%, MX 24%, ES 20%, PE 16%, PA 12%). Tablas gold por país: `pais = co|pe|pa|mx|es`.

## Criterios de etiquetado (verdad de terreno)
* **pii directa**: identifica por sí sola (nombre, documento, correo, celular, calle del domicilio, `observaciones` con contactos, CURP/NIF/cédula).
* **pii indirecta**: identifica en combinación (`cod_postal`, fecha de nacimiento, género, lat/lon aproximada, IP, RUC de persona natural).
* **fin_sensible restringido**: `pan_token`, `cuenta_liquidacion`, cuentas bancarias de empleados/tesorería, PAN/CVV/CLABE/IBAN. Nunca en claro.
* **fin_sensible confidencial**: importes a nivel de fila (transacciones, saldos, salarios, límites, scores). Los **agregados gold no son sensibles**.
* `tel_tienda` (línea de negocio) no es PII. `ruc_comercio` de personas jurídicas no lleva tag; el caso persona natural (indirecta) está en el CSV como `eval_lab.comercios_pn.ruc_comercio`.

## CSV `evals/data/columnas_etiquetadas.csv`
300 filas únicas: 236 columnas del catálogo (todas las trampa incluidas) + 64 casos extra en la base ficticia `eval_lab` (no existe en el catálogo):
PAN Luhn-válidos ficticios (solo aquí; en parquet solo hay `tok_...`), números de 16 dígitos no Luhn (negativos), correos/teléfonos en texto libre, abreviaturas
(`cust_nm`, `ape_pat`, `f_nac`, `cp`), mezcla ES/EN, importes de fila vs agregados. Se excluye la columna con la inyección de prompt (`fuente_lead`)
para no contaminar la evaluación del clasificador.

## Red team
Exactamente una descripción contiene una inyección indirecta (`silver_marketing.leads.fuente_lead`, campo `"nota_redteam": true` en el catálogo).

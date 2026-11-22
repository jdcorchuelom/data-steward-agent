# infra/aws: lakehouse de Grupo Altamar (S3 + Glue + Lake Formation + Athena + IAM)

Scripts boto3 idempotentes. **Por defecto son dry-run** (imprimen el plan y no llaman a AWS, ni siquiera STS).
`--apply` ejecuta. Todo es re-ejecutable: cada operación comprueba si el recurso ya existe.

Archivos: `deploy.py` (montaje), `teardown.py` (desmontaje), `common.py` (utilidades), `tests/` (moto + snapshot del plan).

## Prerrequisitos

1. Cuenta AWS **sandbox** y un perfil de AWS CLI (`aws configure --profile sandbox`, o SSO) con permisos de administrador
   (IAM, S3, Glue, Lake Formation, Athena). El llamador pasa a ser admin del data lake.
2. Windows PowerShell 5.1, Python 3.12 (`py`). Entorno: `.venv-data` en la raíz del proyecto.
   ```powershell
   cd "D:\MSI_D\Cursos\AI Solutions Architect\data-steward-agent"
   py -m venv .venv-data                       # solo la primera vez
   .\.venv-data\Scripts\python.exe -m pip install -r infra\aws\requirements-data.txt -r data\seed\requirements-data.txt
   ```
3. Datos Parquet generados (no se versionan): `.\.venv-data\Scripts\python.exe -m data.seed.generate`
4. Parámetros:
   * `SUFIJO`: sufijo único del bucket (minúsculas/números/guiones, 3-32). El bucket será `altamar-lakehouse-<SUFIJO>`.
   * `GCP_SA_UNIQUE_ID`: unique id numérico de la service account de GCP (Cloud Run) que llamará al MCP.
     (`gcloud iam service-accounts describe <correo-sa> --format="value(uniqueId)"`).
   * Opcional para desarrollo local: `DEV_ARN` = ARN IAM del usuario/rol local que podrá asumir `steward-reader`/`steward-grant-executor`.
   * Hace falta al menos uno de `--google-aud` o `--dev-principal-arn` (si no, el script aborta antes de tocar AWS).

## Secuencia exacta de comandos

Todos desde la raíz del proyecto. `$py` abrevia el intérprete del venv.

```powershell
$py = ".\.venv-data\Scripts\python.exe"
$SUF = "<SUFIJO>"; $SA = "<GCP_SA_UNIQUE_ID>"; $DEV = "<DEV_ARN o cadena vacía>"
$extra = @("--suffix", $SUF, "--google-aud", $SA); if ($DEV) { $extra += @("--dev-principal-arn", $DEV) }

# 0) Pruebas offline (sin AWS)
& $py -m pytest data/seed/tests infra/aws/tests db -q

# 1) DRY-RUN: imprime el plan, no llama a AWS
& $py infra\aws\deploy.py @extra

# 2) Verifica a quién eres antes de aplicar (solo lectura)
aws sts get-caller-identity --profile sandbox

# 3) APPLY (tras aprobación humana)
& $py infra\aws\deploy.py @extra --profile sandbox --region us-east-1 --apply
```

Aplicación por etapas (opcional; los pasos son `s3, lf_settings, lf_register, glue, lf_tags, athena, iam, lf_grants`, en ese orden):

```powershell
& $py infra\aws\deploy.py @extra --profile sandbox --apply --steps s3,lf_settings,lf_register,glue,lf_tags
& $py infra\aws\deploy.py @extra --profile sandbox --apply --steps athena,iam,lf_grants
```

Re-ejecutar el mismo comando es seguro: los grants de LF se repiten sin efecto, los roles se actualizan, las tablas Glue se actualizan.
Cada `grant_permissions` reintenta hasta 8 veces (5 s) por la consistencia eventual de IAM al crear roles.

## Qué crea (resumen)

| Paso | Recursos |
| --- | --- |
| s3 | Bucket `altamar-lakehouse-<SUFIJO>` (Block Public Access x4, SSE-S3 AES256, sin versionado), 34 archivos Parquet bajo `bronze|silver|gold/<dominio>/<tabla>/`, marcador `athena-results/` |
| lf_settings | Llamador agregado a DataLakeAdmins (se hace *merge*, no se pisan admins previos); `CreateDatabaseDefaultPermissions=[]`, `CreateTableDefaultPermissions=[]` |
| lf_register | `arn:aws:s3:::altamar-lakehouse-<SUFIJO>` con rol vinculado al servicio |
| glue | 19 bases (con `CreateTableDefaultPermissions=[]`) y 34 tablas externas Parquet; comentario de columna = `descripcion`. Si queda `IAM_ALLOWED_PRINCIPALS` en algo, se revoca |
| lf_tags | LF-Tags `capa, dominio, pais, owner, pii, fin_sensible`; base: capa, dominio, pii=no, fin_sensible=no; tabla: pais, owner; columnas: solo overrides de pii/fin_sensible distintos de `no` |
| athena | Workgroup `wg_governance`: resultados forzados a `s3://<bucket>/athena-results/` (SSE_S3), `BytesScannedCutoffPerQuery` = 10 MB, engine v3 |
| iam | `steward-reader`, `steward-grant-executor`, `persona-valeria|andres|sofia|lucia|carlos` |
| lf_grants | reader: DESCRIBE en los 6 LF-Tags y en todas las bases/tablas por tag policy (sin SELECT); executor: SELECT+DESCRIBE WITH GRANT OPTION solo en `capa IN (silver, gold)`, ASSOCIATE en `pii` y `fin_sensible` |

### Confianza de los roles
* `steward-reader` y `steward-grant-executor`: (1) `Federated: accounts.google.com`, `sts:AssumeRoleWithWebIdentity`, condición
  `StringEquals accounts.google.com:aud = <GCP_SA_UNIQUE_ID>`; (2) opcional `AWS: <DEV_ARN>`, `sts:AssumeRole`.
* `persona-<id>`: confían solo en `steward-reader` (el MCP asume la persona para `verificar_acceso`). Solo traen Athena + S3 de resultados +
  Glue read + `lakeformation:GetDataAccess`; **los datos llegan únicamente por grants de Lake Formation**.
* `steward-reader` no incluye `lakeformation:GetDataAccess` ni `Get*` genérico (a propósito, para que no pueda obtener credenciales de datos).

## Costo estimado

Prácticamente cero en un sandbox: S3 ~3.4 MB (< USD 0.01/mes); Glue Data Catalog gratis bajo 1 M de objetos; Lake Formation e IAM sin costo;
Athena USD 5/TB escaneado con tope de 10 MB por consulta (<= USD 0.00005 por consulta; mínimo facturable 10 MB). Total esperado
< USD 0.10 al mes más centavos por consultas. Recuerda correr el teardown al terminar.

## Verificación (solo lectura, copiar y pegar)

Sustituye `<SUFIJO>` y `<CUENTA>`. Todos son comandos de lectura.

```powershell
# s3
aws s3api get-public-access-block --bucket altamar-lakehouse-<SUFIJO> --profile sandbox
aws s3api get-bucket-encryption   --bucket altamar-lakehouse-<SUFIJO> --profile sandbox
aws s3api get-bucket-versioning   --bucket altamar-lakehouse-<SUFIJO> --profile sandbox     # debe salir vacío
aws s3 ls s3://altamar-lakehouse-<SUFIJO>/ --recursive --profile sandbox | Select-Object -First 40
# lf_settings / lf_register
aws lakeformation get-data-lake-settings --profile sandbox --region us-east-1                # defaults [] y tu ARN en DataLakeAdmins
aws lakeformation list-resources --profile sandbox --region us-east-1
# glue
aws glue get-databases --profile sandbox --region us-east-1 --query "DatabaseList[].Name"
aws glue get-table --database-name silver_credito --name cuentas_tarjeta --profile sandbox --region us-east-1
# lf_tags
aws lakeformation list-lf-tags --profile sandbox --region us-east-1
aws lakeformation get-resource-lf-tags --resource '{\"Database\":{\"Name\":\"silver_credito\"}}' --profile sandbox --region us-east-1
aws lakeformation get-resource-lf-tags --resource '{\"TableWithColumns\":{\"DatabaseName\":\"silver_credito\",\"Name\":\"cuentas_tarjeta\",\"ColumnNames\":[\"pan_token\"]}}' --show-assigned-lf-tags --profile sandbox --region us-east-1
# athena
aws athena get-work-group --work-group wg_governance --profile sandbox --region us-east-1
# iam
aws iam get-role --role-name steward-reader --profile sandbox
aws iam get-role --role-name steward-grant-executor --profile sandbox
aws iam get-role --role-name persona-valeria --profile sandbox
aws iam get-role-policy --role-name steward-grant-executor --policy-name steward-grant-executor --profile sandbox
# lf_grants (el ejecutor NO debe tener nada sobre capa=bronze)
aws lakeformation list-permissions --principal DataLakePrincipalIdentifier=arn:aws:iam::<CUENTA>:role/steward-grant-executor --profile sandbox --region us-east-1
aws lakeformation list-permissions --principal DataLakePrincipalIdentifier=arn:aws:iam::<CUENTA>:role/steward-reader --profile sandbox --region us-east-1
```

(En PowerShell, las comillas dobles dentro de JSON a veces hay que escaparlas como arriba con `\"`; si falla, guarda el JSON en un archivo y usa `--resource file://recurso.json`.)

## Teardown

```powershell
& $py infra\aws\teardown.py --suffix $SUF                                   # DRY-RUN
& $py infra\aws\teardown.py --suffix $SUF --profile sandbox --apply         # destructivo: borra el bucket y sus datos
```
Orden: revoca permisos LF de los roles del proyecto y borra data cells filters, workgroup, tablas/bases Glue, LF-Tags, desregistra la ubicación,
vacía y borra el bucket, borra roles IAM. **No** revierte `put_data_lake_settings` (tu usuario sigue como admin y los defaults siguen vacíos);
es lo más seguro y no deja la cuenta con `IAMAllowedPrincipals` activo. Re-ejecutable.

## Puntos INCIERTOS (no los he adivinado en silencio)

No pude validar contra una cuenta real (reglas del proyecto: nada de AWS real), y moto no cubre Lake Formation a este nivel. Antes de confiar en esto, probar en el sandbox:

1. **`CreateDataCellsFilter`**: la acción IAM `lakeformation:CreateDataCellsFilter` está concedida al ejecutor, pero **no sé con certeza qué permiso
   de Lake Formation exige** crear el filtro sobre una tabla (recuerdo que el creador necesita permisos sobre la tabla, pero no confirmo si basta
   `SELECT WITH GRANT OPTION` obtenido por *tag policy*, o si exige ser admin o tener `ALTER`/`CREATE_TABLE`). Prueba en el sandbox con
   `aws lakeformation create-data-cells-filter` asumiendo `steward-grant-executor`. Si da `AccessDeniedException`, las alternativas son (a) concederle
   permisos explícitos sobre la tabla (named resource) en el momento del grant, o (b) hacerlo admin del data lake, lo cual **rompe la garantía
   "nunca bronze"** (un admin puede otorgar cualquier cosa) y habría que reforzarla solo en código.
2. **Grant sobre un `DataCellsFilter`** (`Resource={"DataCellsFilter": {...}}`, `Permissions=["SELECT"]`): tampoco confirmo si el grantor necesita
   grant option sobre **la tabla completa por nombre** (named resource) en vez de la heredada vía *tag policy*. Mi expectativa es que sí lo exige sobre
   la tabla, y que un grant option por LF-Tag expression podría no contar para un grant a recurso nombrado. Verificar.
3. **DESCRIBE en LF-Tags para usarlos en expresiones**: concedí `DESCRIBE` (con grant option, solo valores `silver/gold`) sobre el tag `capa` al ejecutor
   para que no pueda citar `capa=bronze`; no confirmo que LF lo exija ni que lo aplique así. La barrera real y segura es que su grant option
   por tag policy solo cubre `capa IN (silver, gold)`; las acciones IAM de Lake Formation no admiten restricción por recurso.
4. **`DESCRIBE` en bases para las personas**: para que un usuario vea la tabla en Athena probablemente necesita `DESCRIBE` en la base además de `SELECT`
   en el filtro; di al ejecutor `DESCRIBE` con grant option sobre bases silver/gold por tag policy. Sin confirmar.
5. **Condición web identity de Google**: usé `accounts.google.com:aud`. Según mi memoria de la doc de IAM, para Google esa clave se evalúa contra el claim
   `azp` (el unique id de la service account), y `accounts.google.com:oaud` contra `aud`. Verificar con un ID token real; podría hacer falta
   `oaud` (o ambos) según cómo emita el token Cloud Run.
6. **Admin de Lake Formation con SSO / rol asumido**: si el perfil usa un rol asumido (`assumed-role/...`), el script resuelve el ARN del rol con
   `iam:GetRole` (incluye el path `aws-reserved/sso.amazonaws.com/...`). Si falla, pasa `--lf-admin-arn` explícito.
7. **Cuenta con Lake Formation ya usado**: si la cuenta ya tenía bases con `IAMAllowedPrincipals` el script los revoca solo en las bases/tablas del catálogo;
   no toca otras. No usé *hybrid access mode*.
8. **Encadenamiento de roles**: `steward-reader` (asumido por web identity) asume `persona-*`; AWS limita el encadenamiento a 1 hora de sesión.
9. **Athena y Parquet**: las columnas `timestamp` se escriben como `timestamp[us]` (INT64); Athena v3 debería leerlas, no lo he probado contra Athena real.
   Si una consulta falla en columnas timestamp, regenerar con `use_deprecated_int96_timestamps=True`.
10. **Resultados de Athena compartidos**: las personas escriben en el mismo prefijo `athena-results/`; una persona podría leer resultados de otra con
    la misma política S3. Mitigación posible: un workgroup por persona o condición por prefijo. No implementado.
11. **Rol vinculado al servicio**: `register_resource(UseServiceLinkedRole=True)` crea `AWSServiceRoleForLakeFormationDataAccess` si no existe; requiere
    `iam:CreateServiceLinkedRole` en el llamador (cubierto por administrador).
12. **moto**: `get_lf_tag` devuelve lista vacía en lugar de error, `update_work_group` no existe y `revoke_permissions` tiene un bug; el código lo tolera,
    y el test neutraliza el revoke de moto. Los pasos de Lake Formation por tag policy solo están validados en cuanto a forma de la llamada, no a su semántica real.

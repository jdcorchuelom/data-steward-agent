"""AWS backend: Glue + Lake Formation + Athena.

Identity separation (the MCP never uses its own broad credentials):
  - steward-reader          : Glue get_table, LF get_resource_lf_tags / list_permissions, Athena sampling.
  - steward-grant-executor  : LF create_data_cells_filter / grant / revoke / add_lf_tags_to_resource.
  - persona-<usuario>       : Athena SELECT ... LIMIT 5 to verify what a user really sees.

Credential acquisition (AWS_AUTH_MODE):
  - "sts"          : sts:AssumeRole using the ambient credentials (local dev, ECS, EC2...).
  - "web_identity" : sts:AssumeRoleWithWebIdentity using a Google ID token (Cloud Run -> AWS OIDC
                     federation). The token comes from AWS_WEB_IDENTITY_TOKEN_FILE if set, otherwise from the
                     GCP metadata server with audience AWS_WEB_IDENTITY_AUDIENCE.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

from ..catalog import Catalog
from ..config import Settings
from ..errors import StewardError
from ..masking import detectar, enmascarar
from .base import SAMPLE_ROWS, Lakehouse, es_filtro_de, expresion_filtro, nombre_filtro

_IDENT = re.compile(r"^[A-Za-z0-9_]+$")
_DENIED_MARKERS = (
    "accessdenied",
    "access denied",
    "insufficient lake formation permission",
    "not authorized",
    "is not authorized",
    "permission denied",
    "entity not found",  # LF hides tables the principal cannot DESCRIBE
    "contains no accessible columns",  # DESCRIBE sin SELECT: Athena devuelve COLUMN_NOT_FOUND
)
SAMPLER_ROLE = "steward-sampler"
_PAIS_RX = re.compile(r"pais_iso\s*=\s*'([A-Z]{2})'", re.IGNORECASE)


class AthenaFailure(Exception):
    def __init__(self, state: str, reason: str):
        super().__init__(f"{state}: {reason}")
        self.state = state
        self.reason = reason


def _is_denied(text: str) -> bool:
    t = text.lower()
    return any(m in t for m in _DENIED_MARKERS)


def _iso_athena(v: str | None) -> str | None:
    """'2026-12-01 00:15:20.000 UTC' -> ISO 8601; None si el formato no es el esperado."""
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.removesuffix(" UTC")).replace(tzinfo=UTC).isoformat()
    except ValueError:
        return None


class AwsLakehouse(Lakehouse):
    def __init__(
        self,
        settings: Settings,
        catalog: Catalog,
        *,
        clients: dict[tuple[str, str | None], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = 1.0,
        max_polls: int = 60,
        id_token_provider: Callable[[], str] | None = None,
    ):
        self.s = settings
        self.catalog = catalog
        self._injected = clients or {}
        self._creds: dict[str, tuple[dict[str, str], datetime]] = {}
        self._cache: dict[tuple[str, str | None], Any] = {}
        self._sleep = sleep
        self._poll = poll_seconds
        self._max_polls = max_polls
        self._id_token_provider = id_token_provider
        arn = settings.executor_role_arn or settings.reader_role_arn or ""
        m = re.match(r"arn:aws[a-z\-]*:iam::(\d{12}):", arn)
        self.account_id = m.group(1) if m else None

    # ------------------------------------------------------------ credentials
    def _google_id_token(self) -> str:
        if self._id_token_provider:
            return self._id_token_provider()
        if self.s.web_identity_token_file:
            with open(self.s.web_identity_token_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        import httpx  # local import: only needed on Cloud Run

        aud = self.s.web_identity_audience
        if not aud:
            raise StewardError("config", "AWS_WEB_IDENTITY_AUDIENCE no esta definido.")
        r = httpx.get(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity",
            params={"audience": aud, "format": "full"},
            headers={"Metadata-Flavor": "Google"},
            timeout=5,
        )
        r.raise_for_status()
        return r.text.strip()

    def _sts(self) -> Any:
        key = ("sts", None)
        if key in self._injected:
            return self._injected[key]
        if key not in self._cache:
            if self.s.aws_auth_mode == "web_identity":
                # AssumeRoleWithWebIdentity is an unsigned call.
                self._cache[key] = boto3.client(
                    "sts", region_name=self.s.aws_region, config=Config(signature_version=UNSIGNED)
                )
            else:
                self._cache[key] = boto3.client("sts", region_name=self.s.aws_region)
        return self._cache[key]

    def _assume(self, role_arn: str, session_name: str, via_reader: bool = False) -> dict[str, str]:
        cached = self._creds.get(role_arn)
        now = datetime.now(UTC)
        if cached and (cached[1] - now).total_seconds() > 300:
            return cached[0]
        try:
            if via_reader:
                # persona-* y steward-sampler solo confian en steward-reader: encadenar roles.
                reader_creds = self._assume(self._role_arn("reader"), "steward-reader")
                sts = self._injected.get(("sts", "reader")) or boto3.client(
                    "sts", region_name=self.s.aws_region, **reader_creds
                )
                resp = sts.assume_role(
                    RoleArn=role_arn, RoleSessionName=session_name[:64], DurationSeconds=3600
                )
            elif self.s.aws_auth_mode == "web_identity":
                resp = self._sts().assume_role_with_web_identity(
                    RoleArn=role_arn,
                    RoleSessionName=session_name[:64],
                    WebIdentityToken=self._google_id_token(),
                    DurationSeconds=3600,
                )
            else:
                resp = self._sts().assume_role(
                    RoleArn=role_arn, RoleSessionName=session_name[:64], DurationSeconds=3600
                )
        except ClientError as e:
            raise _assume_error(role_arn, e) from e
        c = resp["Credentials"]
        creds = {
            "aws_access_key_id": c["AccessKeyId"],
            "aws_secret_access_key": c["SecretAccessKey"],
            "aws_session_token": c["SessionToken"],
        }
        self._creds[role_arn] = (creds, c["Expiration"])
        return creds

    def _role_arn(self, who: str) -> str:
        if who == "reader":
            arn = self.s.reader_role_arn
        elif who == "executor":
            arn = self.s.executor_role_arn
        elif who == "sampler":
            arn = self.s.sampler_role_arn or (
                f"arn:aws:iam::{self.account_id}:role/{SAMPLER_ROLE}" if self.account_id else None
            )
        else:  # persona-<usuario>
            prefix = self.s.persona_role_prefix
            arn = f"{prefix}{who.removeprefix('persona-')}" if prefix else None
        if not arn:
            raise StewardError("config", f"Falta configurar el ARN del rol para '{who}'.")
        return arn

    def _client(self, service: str, who: str) -> Any:
        key = (service, who)
        if key in self._injected:
            return self._injected[key]
        chained = who == "sampler" or who.startswith("persona-")
        creds = self._assume(self._role_arn(who), f"steward-{who}", via_reader=chained)
        # Not cached across credential refresh: boto3 clients are cheap, credentials are cached above.
        return boto3.client(service, region_name=self.s.aws_region, **creds)

    def persona_arn(self, usuario: str) -> str:
        return self._role_arn(f"persona-{usuario}")

    # ----------------------------------------------------------------- helpers
    def _split(self, tabla: str) -> tuple[str, str]:
        db, _, name = tabla.partition(".")
        if not (_IDENT.match(db) and _IDENT.match(name)):
            raise StewardError("tabla_no_existe", f"Nombre de tabla invalido: {tabla}")
        return db, name

    def _catalog_id(self) -> str:
        if not self.account_id:
            raise StewardError("config", "No se pudo deducir el id de cuenta AWS desde los ARNs de roles.")
        return self.account_id

    def _run_athena(
        self, athena: Any, sql: str, database: str | None = None, meta: dict[str, Any] | None = None
    ) -> tuple[list[str], list[list[str | None]]]:
        kwargs: dict[str, Any] = {"QueryString": sql, "WorkGroup": self.s.athena_workgroup}
        if database:
            kwargs["QueryExecutionContext"] = {"Database": database}
        if self.s.athena_results_s3:
            kwargs["ResultConfiguration"] = {"OutputLocation": self.s.athena_results_s3}
        qid = athena.start_query_execution(**kwargs)["QueryExecutionId"]
        for _ in range(self._max_polls):
            qe = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
            st = qe["Status"]
            state = st["State"]
            if state in ("SUCCEEDED", "FAILED", "CANCELLED") and self.on_query and meta:
                stats = qe.get("Statistics") or {}
                self.on_query({**meta, "estado": state, "bytes": int(stats.get("DataScannedInBytes") or 0),
                               "ms": int(stats.get("TotalExecutionTimeInMillis") or 0)})
            if state == "SUCCEEDED":
                break
            if state in ("FAILED", "CANCELLED"):
                raise AthenaFailure(state, st.get("StateChangeReason", ""))
            self._sleep(self._poll)
        else:
            raise StewardError("backend_error", "Athena excedio el tiempo de espera.")
        cols: list[str] = []
        rows: list[list[str | None]] = []
        token = None
        first = True
        while True:
            kw: dict[str, Any] = {"QueryExecutionId": qid}
            if token:
                kw["NextToken"] = token
            res = athena.get_query_results(**kw)
            if first:
                cols = [c["Name"] for c in res["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
            data = res["ResultSet"]["Rows"]
            if first and data:
                data = data[1:]  # header row
            first = False
            for r in data:
                rows.append([d.get("VarCharValue") for d in r["Data"]])
            token = res.get("NextToken")
            if not token:
                break
        return cols, rows

    # ------------------------------------------------------------------ reads
    def obtener_tabla(self, tabla: str) -> dict[str, Any]:
        cat = self.catalog.get(tabla)
        db, name = self._split(tabla)
        glue = self._client("glue", "reader")
        lf = self._client("lakeformation", "reader")
        try:
            t = glue.get_table(DatabaseName=db, Name=name)["Table"]
            tags = lf.get_resource_lf_tags(
                Resource={"Table": {"DatabaseName": db, "Name": name}}, ShowAssignedLFTags=True
            )
        except ClientError as e:
            raise StewardError("backend_error", f"No se pudo leer {tabla}: {_code(e)}") from e
        tab_tags = {x["TagKey"]: x["TagValues"][0] for x in tags.get("LFTagsOnTable", []) if x.get("TagValues")}
        db_tags = {x["TagKey"]: x["TagValues"][0] for x in tags.get("LFTagOnDatabase", []) if x.get("TagValues")}
        col_tags = {
            c["Name"]: {x["TagKey"]: x["TagValues"][0] for x in c.get("LFTags", []) if x.get("TagValues")}
            for c in tags.get("LFTagsOnColumns", [])
        }
        glue_cols = list(t.get("StorageDescriptor", {}).get("Columns", [])) + list(t.get("PartitionKeys", []))
        columnas = []
        for c in glue_cols:
            ccat = cat.column(c["Name"]) or {}
            ct = col_tags.get(c["Name"], {})
            columnas.append(
                {
                    "name": c["Name"],
                    "type": c.get("Type", ccat.get("type", "string")),
                    "descripcion": c.get("Comment") or ccat.get("descripcion", ""),
                    "pii": ct.get("pii", "no"),
                    "fin_sensible": ct.get("fin_sensible", "no"),
                }
            )
        return {
            "tabla": cat.fqn,
            "capa": db_tags.get("capa", cat.capa),
            "dominio": db_tags.get("dominio", cat.dominio),
            "pais": tab_tags.get("pais", cat.pais),
            "owner": tab_tags.get("owner", cat.owner),
            "columnas": columnas,
            "actualizada_en": t["UpdateTime"].isoformat() if t.get("UpdateTime") else None,
        }

    def muestrear_columna(self, tabla: str, columna: str, n: int) -> list[str | None]:
        db, name = self._split(tabla)
        if not _IDENT.match(columna) or self.catalog.get(tabla).column(columna) is None:
            raise StewardError("columna_no_existe", f"La columna '{columna}' no existe en {tabla}.")
        athena = self._client("athena", "sampler")
        sql = f'SELECT "{columna}" FROM "{db}"."{name}" LIMIT {int(n)}'
        try:
            _cols, rows = self._run_athena(
                athena, sql, db, {"tabla": tabla, "operacion": "clasificar", "usuario": None})
        except AthenaFailure as e:
            raise StewardError("backend_error", f"Athena fallo al muestrear: {e.reason[:200]}") from e
        except ClientError as e:
            raise StewardError("backend_error", f"Athena error: {_code(e)}") from e
        return [r[0] for r in rows]

    def perfilar(self, tabla: str, n: int, usuario: str | None = None) -> dict[str, Any]:
        db, name = self._split(tabla)
        self.catalog.get(tabla)
        meta = {"tabla": tabla, "operacion": "perfil", "usuario": usuario}
        frm = f'FROM "{db}"."{name}"'
        try:
            athena = self._client("athena", "sampler")
            try:
                # Columnas ocultas de Athena v3: fecha del Parquet mas reciente = ultima carga real de datos.
                _c, r = self._run_athena(
                    athena, f'SELECT count(*), count(DISTINCT "$path"), max("$file_modified_time") {frm}', db, meta)
                filas, archivos, datos_en = r[0]
            except AthenaFailure as e:
                if _is_denied(e.reason):
                    raise
                _c, r = self._run_athena(athena, f"SELECT count(*) {frm}", db, meta)
                filas, archivos, datos_en = r[0][0], None, None
            cols, rows = self._run_athena(athena, f"SELECT * {frm} LIMIT {int(n)}", db, meta)
        except AthenaFailure as e:
            if _is_denied(e.reason):
                raise StewardError("acceso_denegado", "El rol de muestreo no puede leer esta tabla.") from e
            raise StewardError("backend_error", f"Athena fallo al perfilar: {e.reason[:200]}") from e
        except ClientError as e:
            raise StewardError("backend_error", f"Athena error: {_code(e)}") from e
        return {
            "filas": int(filas or 0),
            "archivos": int(archivos) if archivos else None,
            "datos_en": _iso_athena(datos_en),
            "columnas": cols,
            "muestra": rows,
        }

    def _filtros_tabla(self, usuario: str) -> list[dict[str, Any]]:
        # Lake Formation solo deja listar permisos de otros principales a los admins, y el
        # executor no lo es. El executor si ve los filtros que crea: el usuario va en el nombre.
        lf = self._client("lakeformation", "executor")
        out, token = [], None
        try:
            while True:
                kw: dict[str, Any] = {}
                if token:
                    kw["NextToken"] = token
                res = lf.list_data_cells_filter(**kw)
                for f in res.get("DataCellsFilters", []):
                    if es_filtro_de(f.get("Name", ""), usuario):
                        out.append({k: f[k] for k in ("TableCatalogId", "DatabaseName", "TableName", "Name")})
                token = res.get("NextToken")
                if not token:
                    break
        except ClientError as e:
            raise StewardError("backend_error", f"list_permissions fallo: {_code(e)}") from e
        seen, uniq = set(), []
        for f in out:
            k = (f["DatabaseName"], f["TableName"], f["Name"])
            if k not in seen:
                seen.add(k)
                uniq.append(f)
        return uniq

    def listar_permisos(self, usuario: str) -> list[dict[str, Any]]:
        lf = self._client("lakeformation", "executor")
        res = []
        for f in self._filtros_tabla(usuario):
            filtro, excl = None, []
            try:
                d = lf.get_data_cells_filter(
                    TableCatalogId=f.get("TableCatalogId") or self._catalog_id(),
                    DatabaseName=f["DatabaseName"],
                    TableName=f["TableName"],
                    Name=f["Name"],
                )["DataCellsFilter"]
                filtro = d.get("RowFilter", {}).get("FilterExpression")
                excl = d.get("ColumnWildcard", {}).get("ExcludedColumnNames", []) or []
            except ClientError:
                pass
            res.append(
                {
                    "tabla": f"{f['DatabaseName']}.{f['TableName']}",
                    "filtro_nombre": f["Name"],
                    "filtro": filtro,
                    "columnas_excluidas": excl,
                }
            )
        return res

    def verificar_acceso(self, usuario: str, tabla: str) -> dict[str, Any]:
        db, name = self._split(tabla)
        meta = self.catalog.get(tabla)
        denied = {
            "permitido": False,
            "columnas_visibles": [],
            "filas_muestra": 0,
            "paises_visibles": [],
        }
        try:
            athena = self._client("athena", f"persona-{usuario}")
            cols, rows = self._run_athena(
                athena, f'SELECT * FROM "{db}"."{name}" LIMIT {SAMPLE_ROWS}', db,
                {"tabla": tabla, "operacion": "consulta", "usuario": usuario},
            )
        except StewardError as e:
            if e.code == "acceso_denegado":
                return {**denied, "error": e.mensaje}
            raise
        except AthenaFailure as e:
            if _is_denied(e.reason):
                return {**denied, "error": f"AccessDenied: {e.reason[:300]}"}
            raise StewardError("backend_error", f"Athena fallo: {e.reason[:200]}") from e
        except ClientError as e:
            if _code(e) in ("AccessDeniedException", "AccessDenied") or _is_denied(str(e)):
                return {**denied, "error": f"AccessDenied: {_code(e)}"}
            raise StewardError("backend_error", f"Athena error: {_code(e)}") from e

        muestra = []
        for r in rows:
            row = {}
            for c, v in zip(cols, r, strict=False):
                cm = meta.column(c) or {}
                if cm.get("pii", "no") != "no" or cm.get("fin_sensible", "no") != "no":
                    row[c] = "***"
                elif v is not None and detectar(v):
                    row[c] = enmascarar(v)
                else:
                    row[c] = v
            muestra.append(row)
        paises = self._paises_visibles(usuario, tabla, cols, rows, meta.paises())
        return {
            "permitido": True,
            "error": None,
            "columnas_visibles": cols,
            "filas_muestra": len(muestra),
            "paises_visibles": paises,
            "muestra": muestra,
        }

    def _paises_visibles(self, usuario, tabla, cols, rows, todos) -> list[str]:
        try:
            filtros = [p for p in self.listar_permisos(usuario) if p["tabla"] == tabla]
        except StewardError:
            filtros = []
        if filtros:
            if any(not p["filtro"] for p in filtros):
                return list(todos)
            return sorted({m.upper() for p in filtros for m in _PAIS_RX.findall(p["filtro"])})
        if "pais_iso" in cols:
            i = cols.index("pais_iso")
            return sorted({r[i] for r in rows if r[i]})
        return list(todos)

    # ----------------------------------------------------------------- writes
    def _filter_resource(self, db: str, name: str, fname: str) -> dict[str, Any]:
        return {
            "DataCellsFilter": {
                "TableCatalogId": self._catalog_id(),
                "DatabaseName": db,
                "TableName": name,
                "Name": fname,
            }
        }

    def otorgar(
        self,
        *,
        id_solicitud: str,
        usuario: str,
        tabla: str,
        filtro_pais: str | None,
        columnas_excluidas: list[str],
        expira_en: datetime,
    ) -> str:
        db, name = self._split(tabla)
        fname = nombre_filtro(id_solicitud, tabla, usuario)
        lf = self._client("lakeformation", "executor")
        expr = expresion_filtro(filtro_pais)
        table_data = {
            "TableCatalogId": self._catalog_id(),
            "DatabaseName": db,
            "TableName": name,
            "Name": fname,
            "RowFilter": {"FilterExpression": expr} if expr else {"AllRowsWildcard": {}},
            "ColumnWildcard": (
                {"ExcludedColumnNames": list(columnas_excluidas)} if columnas_excluidas else {}
            ),
        }
        principal = {"DataLakePrincipalIdentifier": self.persona_arn(usuario)}
        try:
            try:
                lf.create_data_cells_filter(TableData=table_data)
            except ClientError as e:
                if _code(e) != "AlreadyExistsException":  # idempotent re-execution
                    raise
            lf.grant_permissions(
                Principal=principal,
                Resource=self._filter_resource(db, name, fname),
                Permissions=["SELECT"],
            )
            lf.grant_permissions(
                Principal=principal,
                Resource={"Table": {"CatalogId": self._catalog_id(), "DatabaseName": db, "Name": name}},
                Permissions=["DESCRIBE"],
            )
        except ClientError as e:
            raise StewardError("backend_error", f"Lake Formation rechazo el grant: {_code(e)}") from e
        # NOTE: Lake Formation has no native expiry; expira_en is enforced by /admin/revocar-vencidos.
        return fname

    def revocar(self, *, id_solicitud: str, usuario: str, tabla: str) -> None:
        db, name = self._split(tabla)
        fname = nombre_filtro(id_solicitud, tabla, usuario)
        lf = self._client("lakeformation", "executor")
        principal = {"DataLakePrincipalIdentifier": self.persona_arn(usuario)}
        try:
            try:
                lf.revoke_permissions(
                    Principal=principal,
                    Resource=self._filter_resource(db, name, fname),
                    Permissions=["SELECT"],
                )
            except ClientError as e:
                if _code(e) not in ("EntityNotFoundException", "InvalidInputException"):
                    raise
            try:
                lf.delete_data_cells_filter(
                    TableCatalogId=self._catalog_id(), DatabaseName=db, TableName=name, Name=fname
                )
            except ClientError as e:
                if _code(e) != "EntityNotFoundException":
                    raise
            # DESCRIBE on the table goes away only when no other filter of the user remains on it.
            restantes = [
                f for f in self._filtros_tabla(usuario) if f["DatabaseName"] == db and f["TableName"] == name
                and f["Name"] != fname
            ]
            if not restantes:
                try:
                    lf.revoke_permissions(
                        Principal=principal,
                        Resource={"Table": {"CatalogId": self._catalog_id(), "DatabaseName": db, "Name": name}},
                        Permissions=["DESCRIBE"],
                    )
                except ClientError as e:
                    if _code(e) not in ("EntityNotFoundException", "InvalidInputException"):
                        raise
        except ClientError as e:
            raise StewardError("backend_error", f"No se pudo revocar: {_code(e)}") from e

    def aplicar_tags(self, tabla: str, columna: str, pii: str, fin_sensible: str) -> None:
        db, name = self._split(tabla)
        if not _IDENT.match(columna):
            raise StewardError("columna_no_existe", f"Columna invalida: {columna}")
        lf = self._client("lakeformation", "executor")
        resource = {
            "TableWithColumns": {
                "CatalogId": self._catalog_id(),
                "DatabaseName": db,
                "Name": name,
                "ColumnNames": [columna],
            }
        }
        tags = [
            {"TagKey": "pii", "TagValues": [pii]},
            {"TagKey": "fin_sensible", "TagValues": [fin_sensible]},
        ]
        try:
            # A key holds a single value per resource: drop the old assignment first (best effort).
            try:
                lf.remove_lf_tags_from_resource(
                    Resource=resource,
                    LFTags=[{"TagKey": "pii", "TagValues": ["no", "indirecta", "directa"]},
                            {"TagKey": "fin_sensible", "TagValues": ["no", "confidencial", "restringido"]}],
                )
            except ClientError:
                pass
            res = lf.add_lf_tags_to_resource(Resource=resource, LFTags=tags)
        except ClientError as e:
            raise StewardError("backend_error", f"No se pudieron aplicar los tags: {_code(e)}") from e
        if res.get("Failures"):
            raise StewardError(
                "backend_error", f"Lake Formation reporto fallas: {res['Failures'][0].get('Error', {})}"
            )

    def ping(self) -> bool:
        return True


def _code(e: ClientError) -> str:
    return e.response.get("Error", {}).get("Code", "ClientError")


def _assume_error(role_arn: str, e: ClientError) -> StewardError:
    if _code(e) in ("AccessDenied", "AccessDeniedException"):
        return StewardError("acceso_denegado", f"AccessDenied al asumir {role_arn.rsplit('/', 1)[-1]}")
    return StewardError("backend_error", f"STS fallo al asumir {role_arn.rsplit('/', 1)[-1]}: {_code(e)}")

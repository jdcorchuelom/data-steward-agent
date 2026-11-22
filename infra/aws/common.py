"""Utilidades compartidas por deploy.py y teardown.py.

Diseño: cada paso es una lista de `Op(label, fn)`. El dry-run imprime las etiquetas; --apply ejecuta
las funciones. Así el plan impreso y lo que se ejecuta salen de la misma fuente.
Ningún código aquí lee `.env` ni credenciales: boto3 usa la cadena estándar (--profile / entorno).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "data" / "catalog" / "catalog.json"
PERSONAS_PATH = ROOT / "config" / "personas.yaml"
OUTPUT_DIR = ROOT / "data" / "seed" / "output"

WORKGROUP = "wg_governance"
BYTES_CUTOFF = 10 * 1024 * 1024  # 10 MB por consulta: mínimo permitido por Athena
RESULTS_PREFIX = "athena-results/"
READER_ROLE = "steward-reader"
EXECUTOR_ROLE = "steward-grant-executor"
PERSONA_PREFIX = "persona-"
PLACEHOLDER_ACCOUNT = "<ACCOUNT_ID>"

LF_TAG_KEYS = ["capa", "dominio", "pais", "owner", "pii", "fin_sensible"]


@dataclass
class Op:
    label: str
    fn: Callable[["Ctx"], None]


@dataclass
class Step:
    name: str
    description: str
    ops: List[Op] = field(default_factory=list)


@dataclass
class Ctx:
    profile: Optional[str] = None
    region: str = "us-east-1"
    suffix: str = "<suffix>"
    apply: bool = False
    google_aud: Optional[str] = None  # unique id de la service account de GCP
    dev_principal_arn: Optional[str] = None
    lf_admin_arn: Optional[str] = None
    account_id: str = PLACEHOLDER_ACCOUNT
    caller_arn: str = "<CALLER_ARN>"
    catalog: dict = field(default_factory=dict)
    personas: list = field(default_factory=list)
    session: object = None
    clients: dict = field(default_factory=dict)  # permite inyectar stubs en tests
    sleep: Callable[[float], None] = time.sleep
    log: Callable[[str], None] = print

    @property
    def bucket(self) -> str:
        return f"altamar-lakehouse-{self.suffix}"

    def arn_role(self, name: str) -> str:
        return f"arn:aws:iam::{self.account_id}:role/{name}"

    @property
    def reader_arn(self) -> str:
        return self.arn_role(READER_ROLE)

    @property
    def executor_arn(self) -> str:
        return self.arn_role(EXECUTOR_ROLE)

    @property
    def workgroup_arn(self) -> str:
        return f"arn:aws:athena:{self.region}:{self.account_id}:workgroup/{WORKGROUP}"

    def client(self, name: str):
        if name not in self.clients:
            if self.session is None:
                import boto3
                self.session = boto3.Session(profile_name=self.profile, region_name=self.region)
            self.clients[name] = self.session.client(name, region_name=self.region)
        return self.clients[name]

    def persona_role(self, uid: str) -> str:
        return f"{PERSONA_PREFIX}{uid}"


def load_catalog(path: Path = CATALOG_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_personas(path: Path = PERSONAS_PATH) -> list:
    import yaml
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))["usuarios"]


def add_common_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--apply", action="store_true", help="ejecuta de verdad (sin esto es dry-run: solo imprime el plan)")
    ap.add_argument("--profile", default=None, help="perfil de AWS CLI (credenciales del sandbox)")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--suffix", default=None, help="sufijo único del bucket: altamar-lakehouse-<suffix> (obligatorio con --apply)")
    ap.add_argument("--steps", default=None, help="lista de pasos separados por coma (por defecto todos)")
    ap.add_argument("--catalog", default=str(CATALOG_PATH))


def validate_suffix(suffix: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,30}[a-z0-9]", suffix or ""):
        raise SystemExit("--suffix debe ser minúsculas/números/guiones (3-32 caracteres), p.ej. jd2026")


def resolve_identity(ctx: Ctx) -> None:
    """Solo en --apply: obtiene cuenta y ARN de IAM del llamador (no es una llamada de escritura)."""
    ident = ctx.client("sts").get_caller_identity()
    ctx.account_id = ident["Account"]
    arn = ident["Arn"]
    if ctx.lf_admin_arn:
        ctx.caller_arn = ctx.lf_admin_arn
        return
    m = re.match(r"arn:aws:sts::(\d+):assumed-role/([^/]+)/", arn)
    if m:  # rol asumido (p.ej. SSO): Lake Formation necesita el ARN del rol IAM, con su path real
        role = ctx.client("iam").get_role(RoleName=m.group(2))["Role"]
        arn = role["Arn"]
    ctx.caller_arn = arn


def run_plan(ctx: Ctx, steps: List[Step], only: Optional[List[str]] = None) -> int:
    names = [s.name for s in steps]
    if only:
        bad = [o for o in only if o not in names]
        if bad:
            raise SystemExit(f"paso desconocido {bad}; válidos: {names}")
        steps = [s for s in steps if s.name in only]
    mode = "APPLY" if ctx.apply else "DRY-RUN (no se llama a AWS)"
    ctx.log(f"== {mode} | cuenta={ctx.account_id} región={ctx.region} bucket={ctx.bucket} ==")
    for s in steps:
        ctx.log(f"\n[{s.name}] {s.description}")
        for op in s.ops:
            ctx.log(f"  - {op.label}")
            if ctx.apply:
                op.fn(ctx)
    ctx.log("\nListo." if ctx.apply else "\nDry-run terminado. Repite con --apply para ejecutar.")
    return 0


def aws_retry(ctx: Ctx, fn, codes=("InvalidInputException", "EntityNotFoundException", "AccessDeniedException", "MalformedPolicyDocument"),
              tries: int = 8, delay: float = 5.0):
    """Reintenta por consistencia eventual de IAM (un rol recién creado tarda en ser visible para LF/IAM)."""
    from botocore.exceptions import ClientError
    for i in range(tries):
        try:
            return fn()
        except ClientError as e:
            if e.response["Error"]["Code"] not in codes or i == tries - 1:
                raise
            ctx.sleep(delay)


def err_code(e) -> str:
    return getattr(e, "response", {}).get("Error", {}).get("Code", "")


def main_boilerplate(ctx_args, builder, label: str) -> int:
    """Construye el Ctx desde los argumentos y corre el plan."""
    ctx = Ctx(profile=ctx_args.profile, region=ctx_args.region, apply=ctx_args.apply,
              google_aud=getattr(ctx_args, "google_aud", None),
              dev_principal_arn=getattr(ctx_args, "dev_principal_arn", None),
              lf_admin_arn=getattr(ctx_args, "lf_admin_arn", None))
    if ctx.apply:
        validate_suffix(ctx_args.suffix)
    ctx.suffix = ctx_args.suffix or "<suffix>"
    ctx.catalog = load_catalog(Path(ctx_args.catalog))
    ctx.personas = load_personas()
    if ctx.apply:
        resolve_identity(ctx)
    steps = builder(ctx)
    only = [x.strip() for x in ctx_args.steps.split(",")] if ctx_args.steps else None
    return run_plan(ctx, steps, only)


__all__ = [n for n in dir() if not n.startswith("_")]
sys.dont_write_bytecode = False

"""Deja la raiz del repositorio en sys.path para importar infra.aws.verify.

Este shell trae AWS_PROFILE=sin-acceso-offline a proposito. Los tests no
deben leer ese perfil: solo usan Stubber.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.pop("AWS_PROFILE", None)
os.environ.pop("AWS_DEFAULT_PROFILE", None)
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

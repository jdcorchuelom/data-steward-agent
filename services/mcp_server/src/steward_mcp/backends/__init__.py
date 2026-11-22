from __future__ import annotations

from ..catalog import Catalog
from ..config import Settings
from .base import Lakehouse


def crear_backend(settings: Settings, catalog: Catalog) -> Lakehouse:
    if settings.backend_mode == "aws":
        from .aws import AwsLakehouse

        return AwsLakehouse(settings, catalog)
    from .fake import FakeLakehouse

    return FakeLakehouse(catalog)


__all__ = ["Lakehouse", "crear_backend"]

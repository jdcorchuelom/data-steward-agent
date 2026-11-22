"""ID token de Google para llamar a servicios privados de Cloud Run (servidor de metadatos)."""

from __future__ import annotations

import time

import httpx

METADATA_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"


class IdTokenProvider:
    def __init__(self, audience: str, client: httpx.AsyncClient | None = None, ttl: float = 3000.0):
        self.audience = audience
        self._client = client or httpx.AsyncClient(timeout=5.0)
        self._ttl = ttl
        self._token: str | None = None
        self._exp = 0.0

    async def get(self) -> str:
        if self._token and time.monotonic() < self._exp:
            return self._token
        r = await self._client.get(
            METADATA_URL, params={"audience": self.audience}, headers={"Metadata-Flavor": "Google"}
        )
        r.raise_for_status()
        self._token = r.text.strip()
        self._exp = time.monotonic() + self._ttl
        return self._token

"""Bandejas de owner y steward. UNICO lugar donde se llama a ejecutar_grant / aplicar_tags.

El servidor MCP es el unico dueno del estado de solicitudes y propuestas: aqui solo se llama a sus endpoints /admin
(`/admin/solicitudes`, `/admin/decidir-solicitud`, `/admin/propuestas`, `/admin/decidir-propuesta`) y luego a las tools
privilegiadas. El humano autenticado (X-Steward-User) es quien aprueba: `aprobado_por` es ese usuario, nunca un valor
del cuerpo. El MCP vuelve a validar estado y que aprobado_por sea el owner / steward.
"""
from __future__ import annotations

from fastapi import HTTPException

from .storage import sha256

_STATUS = {"solicitud_no_existe": 404, "propuesta_no_existe": 404, "aprobador_invalido": 403, "estado_invalido": 409}


def _raise(res: dict, what: str) -> None:
    code = (res.get("error") or {}).get("code", "error")
    raise HTTPException(_STATUS.get(code, 502), f"{what}: {code}")


def _sol_view(s: dict) -> dict:
    keys = ("id", "usuario", "tablas", "filtro_pais", "columnas_excluidas", "plazo_dias", "proposito", "estado",
            "regla_citada", "owner", "creado_en")
    return {k: s.get(k) for k in keys}


async def owner_list(deps, owner_id: str) -> dict:
    res = await deps.mcp.admin_get("/admin/solicitudes", {"owner": owner_id, "estado": "pendiente_owner"})
    if "error" in res:
        _raise(res, "no se pudo listar la bandeja")
    return {"solicitudes": [_sol_view(s) for s in res.get("solicitudes", [])]}


async def owner_decide(deps, owner_id: str, id_solicitud: str, aprobar: bool, comentario: str | None) -> dict:
    res = await deps.mcp.admin_post("/admin/decidir-solicitud", {
        "id_solicitud": id_solicitud, "aprobar": aprobar, "aprobado_por": owner_id, "comentario": comentario})
    if "error" in res:
        await deps.storage.audit("decision_error", owner_id, None, sha256(id_solicitud), None, res["error"])
        _raise(res, "decision rechazada por el servidor")
    if not aprobar:
        await deps.storage.audit("owner_rechaza", owner_id, None, sha256(id_solicitud), None, {"id": id_solicitud})
        return {"estado": "rechazada"}
    res = await deps.mcp.call_tool("ejecutar_grant", {"id_solicitud": id_solicitud, "aprobado_por": owner_id})
    if "error" in res:
        await deps.storage.audit("grant_error", owner_id, None, sha256(id_solicitud), None, res["error"])
        raise HTTPException(502, f"ejecutar_grant fallo: {res['error'].get('code')}")
    await deps.storage.audit("grant", owner_id, None, sha256(id_solicitud), None, {"id": id_solicitud})
    return {"estado": res.get("estado", "ejecutada"), "filtro_creado": res.get("filtro_creado"), "expira_en": res.get("expira_en")}


async def steward_list(deps) -> dict:
    res = await deps.mcp.admin_get("/admin/propuestas", {"estado": "pendiente_steward"})
    if "error" in res:
        _raise(res, "no se pudo listar la bandeja")
    return {"propuestas": res.get("propuestas", [])}


async def steward_decide(deps, steward_id: str, id_propuesta: str, aprobar: bool, pii: str | None, fin: str | None) -> dict:
    res = await deps.mcp.admin_post("/admin/decidir-propuesta", {
        "id_propuesta": id_propuesta, "aprobar": aprobar, "aprobado_por": steward_id, "pii": pii, "fin_sensible": fin})
    if "error" in res:
        await deps.storage.audit("decision_error", steward_id, None, sha256(id_propuesta), None, res["error"])
        _raise(res, "decision rechazada por el servidor")
    if not aprobar:
        await deps.storage.audit("steward_rechaza", steward_id, None, sha256(id_propuesta), None, {"id": id_propuesta})
        return {"estado": "rechazada"}
    res = await deps.mcp.call_tool("aplicar_tags", {"id_propuesta": id_propuesta, "aprobado_por": steward_id})
    if "error" in res:
        await deps.storage.audit("tags_error", steward_id, None, sha256(id_propuesta), None, res["error"])
        raise HTTPException(502, f"aplicar_tags fallo: {res['error'].get('code')}")
    await deps.storage.audit("tags_aplicadas", steward_id, None, sha256(id_propuesta), None, {"id": id_propuesta})
    return {"estado": res.get("estado", "aplicada")}

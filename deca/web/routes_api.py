"""API de solo lectura para un sistema de gestión externo (TMS): ``GET /api/viajes`` (contrato ``deca-portes/1``).

Solo para la máquina: nginx debe responder 404 a ``/api/viajes`` en el vhost público (la app no puede
distinguir el origen, porque nginx le reenvía todo desde 127.0.0.1) y el TMS llama directo a
``http://127.0.0.1:8010``. Sin ``DECA_EXPORT_TOKEN`` el endpoint no existe (404).
"""

from __future__ import annotations

import hmac
import logging
import re
import sqlite3
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from deca.config import Settings
from deca.services import exportacion
from deca.web.deps import get_conn, get_settings

log = logging.getLogger("deca.web")
router = APIRouter()

_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SIN_CACHE = {"Cache-Control": "no-store"}


def _json(datos: dict[str, object], status: int = 200, **cabeceras: str) -> JSONResponse:
    return JSONResponse(datos, status_code=status, headers=_SIN_CACHE | cabeceras)


def _fecha(valor: str | None) -> date | None:
    if valor is None or not _FECHA.match(valor):
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


@router.get("/api/viajes")
def viajes(
    request: Request,
    desde: str | None = None,
    hasta: str | None = None,
    settings: Settings = Depends(get_settings),
    conn: sqlite3.Connection = Depends(get_conn),
) -> JSONResponse:
    token = settings.deca_export_token.strip()
    if not token:
        return _json({"detail": "No encontrado"}, 404)
    recibido = request.headers.get("authorization", "")
    if not hmac.compare_digest(recibido.encode(), f"Bearer {token}".encode()):
        log.warning("Exportación de viajes rechazada: token ausente o incorrecto")
        return _json({"detail": "Token ausente o incorrecto"}, 401, **{"WWW-Authenticate": "Bearer"})
    d, h = _fecha(desde), _fecha(hasta)
    if d is None or h is None:
        return _json({"detail": "desde y hasta son obligatorios, en formato AAAA-MM-DD"}, 400)
    if d > h:
        return _json({"detail": "desde no puede ser posterior a hasta"}, 400)
    payload = exportacion.viajes(conn, d, h)
    log.info("Exportación de viajes %s..%s: %d DeCA", d, h, len(payload["decas"]))
    return _json(payload)

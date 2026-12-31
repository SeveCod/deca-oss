"""Rutas públicas sin sesión: PDF del DeCA, QR, ejemplar del cargador (``/c/<token>``), healthz y PWA.

Con el vhost de ejemplo nginx sirve ``/d/`` directamente desde ``data/public/``; esta ruta es el respaldo: responde las
URL retiradas (410/404) y sirve ``/d/`` si el proxy no lo hace.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from collections import deque
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from deca import db
from deca.config import Settings
from deca.models import TAMANO_MAX_PDF
from deca.services import decas, fichas, publicacion, qr
from deca.web.deps import get_conn, get_settings, id_o_none, render

log = logging.getLogger("deca.web")
router = APIRouter()

STATIC_DIR = Path(__file__).with_name("static")
# Solo UUID v4 en minúsculas: impide path traversal y rutas arbitrarias en public/
_UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
# El enlace del cargador es un secreto en la URL: que no se indexe ni se filtre por Referer
_CABECERAS_ENLACE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}


def _no_encontrado() -> JSONResponse:
    return JSONResponse({"detail": "No encontrado"}, status_code=404, headers={"Cache-Control": "no-store"})


def _uuid_de(fichero: str, extension: str) -> str | None:
    if not fichero.endswith(extension):
        return None
    uid = fichero[: -len(extension)]
    return uid if _UUID4.match(uid) else None


@router.api_route("/d/{fichero}", methods=["GET", "HEAD"])  # HEAD: curl -sI, monitores
def pdf_publico(
    fichero: str, settings: Settings = Depends(get_settings), conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    """PDF directo de la URL activa. En producción también llega aquí lo que nginx no encuentra en
    ``data/public/`` (``try_files … @retirado``): una versión sustituida responde 410 en texto plano con la
    versión vigente («sustituido por vN», sin revelar su URL) o «anulado» si la última se anuló; lo demás, 404."""
    uid = _uuid_de(fichero, ".pdf")
    if uid is None:
        return _no_encontrado()
    ruta = publicacion.ruta_publica(settings, uid)
    if not ruta.is_file():
        vigente = decas.version_vigente_de_sustituido(conn, uid)
        if vigente is None:
            return _no_encontrado()
        # Si la última versión emitida se anuló, no hay ninguna válida: se dice eso y no «sustituido por»
        estado = "anulado" if vigente.estado == "anulado" else f"sustituido por v{vigente.version}"
        return PlainTextResponse(f"DeCA {vigente.numero}: {estado}\n", status_code=410,
                                 headers={"Cache-Control": "no-store"})
    return FileResponse(
        ruta,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'inline; filename="deca-{uid}.pdf"',
            # Lleva NIF, direcciones y matrícula: si la URL se filtra, que no acabe en un buscador
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


@router.api_route("/qr/{fichero}", methods=["GET", "HEAD"])
def qr_publico(
    fichero: str,
    settings: Settings = Depends(get_settings),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    uid = _uuid_de(fichero, ".png")
    if uid is None:
        return _no_encontrado()
    existe = publicacion.ruta_publica(settings, uid).is_file() or conn.execute(
        "SELECT 1 FROM decas WHERE uuid_url = ?", (uid,)
    ).fetchone() is not None
    if not existe:
        return _no_encontrado()
    return Response(
        qr.qr_png(publicacion.url_publica(settings, uid)),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _verificar(request: Request, conn: sqlite3.Connection, fichero: str, coincide: bool | None) -> Response:
    uid = fichero if _UUID4.match(fichero) else None
    encontrado = decas.verificacion(conn, uid) if uid else None
    if encontrado is None:
        return _no_encontrado()
    deca, ultima = encontrado
    resp = render(request, "publico/verificar.html",
                  {"deca": deca, "ultima": ultima, "coincide": coincide, "uuid": uid})
    resp.headers.update(_CABECERAS_ENLACE)
    return resp


@router.get("/v/{uuid}")
def verificar_deca(request: Request, uuid: str, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Estado público de un DeCA por la URL de su QR: número, versión, vigencia y huella SHA-256 del PDF."""
    return _verificar(request, conn, uuid, None)


@router.post("/v/{uuid}")
async def comprobar_pdf(
    request: Request, uuid: str, pdf: UploadFile = File(...), conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    """¿Este PDF es byte a byte el que se emitió? Compara su SHA-256 con el guardado al generarlo."""
    contenido = await pdf.read(TAMANO_MAX_PDF + 1)
    encontrado = decas.verificacion(conn, uuid) if _UUID4.match(uuid) else None
    coincide = None if encontrado is None else (
        len(contenido) <= TAMANO_MAX_PDF and hashlib.sha256(contenido).hexdigest() == encontrado[0].hash_pdf)
    return _verificar(request, conn, uuid, coincide)


@router.get("/c/{token}")
def ejemplar_cargador(
    request: Request, token: str, conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    """Ejemplar del cargador (art. 8): sus DeCA con el PDF archivado, mientras dure la conservación."""
    cargador = fichas.cargador_por_enlace(conn, token)
    if cargador is None:
        return _no_encontrado()
    resp = render(request, "publico/cargador.html",
                  {"cargador": cargador, "lista": decas.de_cargador(conn, cargador.id)})
    resp.headers.update(_CABECERAS_ENLACE)
    return resp


@router.get("/c/{token}/{fichero}")
def ejemplar_cargador_pdf(
    token: str, fichero: str,
    conn: sqlite3.Connection = Depends(get_conn), settings: Settings = Depends(get_settings),
) -> Response:
    cargador = fichas.cargador_por_enlace(conn, token)
    deca_id = id_o_none(fichero.removesuffix(".pdf"))
    if cargador is None or not fichero.endswith(".pdf") or deca_id is None:
        return _no_encontrado()
    encontrado = decas.pdf_de_cargador(conn, settings, cargador.id, deca_id)
    if encontrado is None:
        return _no_encontrado()
    deca, ruta = encontrado
    log.info("Ejemplar del cargador %s descargado: DeCA %s v%s", cargador.id, deca.numero, deca.version)
    return FileResponse(
        ruta, media_type="application/pdf",
        headers={**_CABECERAS_ENLACE,
                 "Content-Disposition": f'inline; filename="deca-{deca.numero}-v{deca.version}.pdf"'},
    )


# Ráfaga de 5xx: la cuenta va en memoria (un solo proceso de uvicorn), no en la BD ni en disco, que son justo lo
# que falla en un 503. /healthz la delata y ``vigilar`` (APP_HEALTHZ_URL) avisa y corta el latido.
RAFAGA_ERRORES = 5
RAFAGA_VENTANA_S = 15 * 60
_errores_5xx: deque[float] = deque(maxlen=RAFAGA_ERRORES)


def anotar_error_5xx(ahora: float | None = None) -> None:
    _errores_5xx.append(time.monotonic() if ahora is None else ahora)


def olvidar_errores_5xx() -> None:
    _errores_5xx.clear()


def rafaga_de_errores(ahora: float | None = None) -> bool:
    """``RAFAGA_ERRORES`` respuestas 5xx en los últimos ``RAFAGA_VENTANA_S`` segundos."""
    ahora = time.monotonic() if ahora is None else ahora
    return len(_errores_5xx) == RAFAGA_ERRORES and ahora - _errores_5xx[0] <= RAFAGA_VENTANA_S


@router.api_route("/healthz", methods=["GET", "HEAD"])
def healthz(settings: Settings = Depends(get_settings)) -> JSONResponse:
    """Público: solo dice si la app responde, puede leer su BD y no está dando errores en ráfaga (503 si no, con un
    motivo fijo; el detalle, al log). Versión y configuración, con ``python -m deca estado``."""
    try:
        with closing(db.connect(settings)) as conn:
            conn.execute("SELECT 1 FROM usuarios LIMIT 1").fetchall()
    except (sqlite3.Error, OSError) as e:  # BD dañada o carpeta de datos inaccesible
        log.error("healthz: la BD no responde: %s", e)
        return JSONResponse({"ok": False, "motivo": "bd"}, status_code=503)
    if rafaga_de_errores():
        return JSONResponse({"ok": False, "motivo": "errores"}, status_code=503)
    return JSONResponse({"ok": True})


@router.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )

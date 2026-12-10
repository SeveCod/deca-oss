"""Fábrica de la app FastAPI.

``create_app(settings)`` prepara directorios, migra la BD y monta rutas, estáticos y manejadores.
``app`` (para ``uvicorn deca.web.app:app``) se crea de forma perezosa al pedirlo, para que importar
``create_app`` en los tests no cree ``./data`` con los ajustes por defecto.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from deca import db
from deca.config import Settings
from deca.services import decas, fichas
from deca.web import (
    deps,
    routes_api,
    routes_auth,
    routes_conductor,
    routes_decas,
    routes_fichas,
    routes_publico,
    routes_telegram,
    routes_terceros,
)

log = logging.getLogger("deca.web")

STATIC_DIR = Path(__file__).with_name("static")

# Rutas con un secreto dentro: el webhook de Telegram y el enlace privado del cargador (/c/<token>)
_RUTA_SECRETA = re.compile(r"(/telegram/webhook/|/c/)[^\s?\"/]+")


class FiltroRutasSecretas(logging.Filter):
    """Tapa el secreto de ``/telegram/webhook/<secreto>`` y de ``/c/<token>`` en el access log de uvicorn.

    uvicorn escribe ``logger.info('%s - "%s %s HTTP/%s" %d', cliente, metodo, ruta, version, estado)``:
    la ruta va en ``record.args``, así que se sustituye ahí (y en ``record.msg`` por si otro formato
    la trae ya interpolada)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _RUTA_SECRETA.sub(r"\1***", record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                _RUTA_SECRETA.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        return True


def _instalar_filtro_access_log() -> None:
    acceso = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, FiltroRutasSecretas) for f in acceso.filters):
        acceso.addFilter(FiltroRutasSecretas())


# Solo recursos propios: si algún día se cuela una inyección en una plantilla, el navegador no ejecuta
# nada en línea ni carga nada de fuera (app.js y escaner.js son ficheros aparte, compatibles con esto)
CSP = ("default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
_METODOS_SEGUROS = {"GET", "HEAD", "OPTIONS"}


def _otro_origen(request: Request, base_url: str) -> bool:
    """POST desde otra web: SameSite=Lax no lo frena si viene de otro subdominio del mismo sitio
    (p. ej. otra app en *.ejemplo.com). El webhook de Telegram no es un navegador y queda fuera."""
    if request.method in _METODOS_SEGUROS or request.url.path.startswith("/telegram/webhook/"):
        return False
    sitio = request.headers.get("sec-fetch-site")
    if sitio is not None:
        return sitio not in ("same-origin", "none")
    origen = request.headers.get("origin")
    return origen is not None and origen != base_url.rstrip("/")


def _error(request: Request, status: int, titulo: str, texto: str) -> Response:
    return deps.render(
        request, "error.html", {"titulo": titulo, "texto": texto}, status_code=status,
        usuario=getattr(request.state, "usuario", None),
    )


def create_app(settings: Settings) -> FastAPI:
    _instalar_filtro_access_log()
    settings.preparar_directorios()
    settings.asegurar_clave()
    conn = db.connect(settings)
    try:
        db.migrate(conn)
    finally:
        conn.close()

    app = FastAPI(title=settings.app_nombre, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.templates = deps.crear_templates(settings.app_nombre, settings.zona_horaria)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.middleware("http")
    async def _cabeceras_y_origen(request: Request, call_next: Any) -> Response:
        if _otro_origen(request, settings.base_url):
            log.warning("POST de otro origen rechazado: %s %s", request.url.path, request.headers.get("origin"))
            return Response("Petición de otro origen", status_code=403, media_type="text/plain")
        resp: Response = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", CSP)
        return resp

    for modulo in (routes_publico, routes_auth, routes_fichas, routes_decas, routes_conductor,
                   routes_telegram, routes_terceros, routes_api):
        app.include_router(modulo.router)

    @app.exception_handler(deps.NoAutenticado)
    async def _sin_sesion(request: Request, exc: deps.NoAutenticado) -> Response:
        destino = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(destino, safe='')}", status_code=303)

    @app.exception_handler(deps.Prohibido)
    async def _prohibido(request: Request, exc: deps.Prohibido) -> Response:
        return _error(request, 403, "Sin permiso", "Esta sección es solo para oficina.")

    @app.exception_handler(decas.NoEncontrado)
    @app.exception_handler(fichas.FichaNoEncontrada)
    @app.exception_handler(OverflowError)  # un id de la ruta mayor que un INTEGER de SQLite: no existe
    async def _no_encontrado(request: Request, exc: Exception) -> Response:
        return _error(request, 404, "No encontrado", "Lo que buscas no existe o no tienes acceso.")

    @app.exception_handler(decas.DecaError)
    async def _dominio(request: Request, exc: decas.DecaError) -> Response:
        log.warning("Error de dominio no capturado en %s: %s", request.url.path, exc)
        return _error(request, 409, "No se pudo completar", str(exc))

    @app.exception_handler(RequestValidationError)
    async def _peticion_mal_formada(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/"):  # la API sigue respondiendo JSON
            return await request_validation_exception_handler(request, exc)
        if any(e.get("loc", [None])[0] == "path" for e in exc.errors()):  # /decas/abc: ese recurso no existe
            return _error(request, 404, "No encontrado", "Lo que buscas no existe o no tienes acceso.")
        return _error(request, 422, "Datos incompletos", "Faltan datos en el formulario o no son válidos.")

    @app.exception_handler(OSError)
    @app.exception_handler(sqlite3.Error)
    async def _disco_o_bd(request: Request, exc: Exception) -> Response:
        log.error("Fallo de disco o de BD en %s", request.url.path, exc_info=exc)
        return _error(request, 503, "No se pudo completar",
                      "Fallo de disco o base de datos ocupada. No se ha guardado ni emitido nada: vuelve a intentarlo"
                      " en un momento y, si se repite, avisa a quien mantiene la app.")

    @app.exception_handler(Exception)
    async def _inesperado(request: Request, exc: Exception) -> Response:
        log.error("Error inesperado en %s", request.url.path, exc_info=exc)
        resp = _error(request, 500, "Error interno",
                      "Algo ha fallado en la app. Si estabas guardando o emitiendo, comprueba el resultado antes de"
                      " repetirlo.")
        resp.headers.setdefault("Content-Security-Policy", CSP)  # corre fuera del middleware que la pone
        return resp

    log.info("App DeCA lista (data_dir=%s, empresa_completa=%s, telegram=%s)", settings.data_dir,
             settings.empresa_completa, settings.telegram_activo)
    return app


_app: FastAPI | None = None


def __getattr__(nombre: str) -> Any:
    # PEP 562: `from deca.web.app import app` y uvicorn llegan aquí la primera vez.
    global _app
    if nombre == "app":
        if _app is None:
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
            _app = create_app(Settings())
        return _app
    raise AttributeError(nombre)

"""Dependencias FastAPI compartidas: ajustes, conexión por petición, sesión, roles y render de plantillas.

La conexión SQLite se abre en cada petición y se cierra al terminar (VPS pequeño: no hace falta pool).
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from starlette.datastructures import FormData

from deca import auth, db
from deca.config import Settings
from deca.models import Deca, Usuario
from deca.services import fichas
from deca.services.captura import MAX_ALBARANES, MENSAJE_QR_DECA_PAPEL
from deca.services.decas import ESTADOS_ANULABLES, ESTADOS_FINALIZADOS, ESTADOS_MODIFICABLES
from deca.services.pdf import fmt_peso
from deca.tiempo import fmt_madrid

log = logging.getLogger("deca.web")

COOKIE_SESION = "deca_sesion"
TEMPLATES_DIR = Path(__file__).with_name("templates")

ESTADOS: dict[str, str] = {
    "borrador": "Borrador",
    "generado": "Generado",
    "en_ruta": "En ruta",
    "entregado": "Entregado",
    "sustituido": "Sustituido",
    "anulado": "Anulado",
}

# Resultado de la validación de un DeCA de tercero
VALIDACION: dict[str, str] = {"ok": "Correcto", "aviso": "Con avisos", "error": "Con errores"}

# Mensajes flash por código (?msg=codigo): nunca se pinta texto arbitrario de la URL.
MENSAJES: dict[str, str] = {
    "guardado": "Borrador guardado.",
    "albaranes_nuevos": ("Se han añadido albaranes por el bot mientras editabas: están al final de la lista. "
                         "Revísalos y vuelve a generar."),
    "generado": "DeCA generado y publicado. Ya puede salir el camión.",
    "en_ruta": "Marcado en ruta.",
    "anulado": "DeCA anulado.",
    "modificado": "Nueva versión generada; la anterior queda sustituida.",
    "no_editable": "Ese DeCA ya no se puede editar: usa «Modificar».",
    "no_modificable": "Solo se modifican DeCA generados o en ruta.",
    "transicion": "Esa acción no está permitida en el estado actual.",
    "motivo": "El motivo es obligatorio.",
    "sin_cargadores": "Da de alta al menos un cargador antes de crear un DeCA.",
    "foto_invalida": "Ningún fichero era una imagen válida (usa JPEG o PNG).",
    "sin_fotos": f"Elige entre 1 y {MAX_ALBARANES} fotos: una por albarán.",
    "terceros_guardados": "El DeCA del cargador ya está guardado en «Terceros». Aquí quedan los demás albaranes.",
    "qr_ilegible": "No se lee el QR «DeCA» (el que lleva ese rótulo): repite la foto más cerca.",
    "qr_ilegible_deca_papel": MENSAJE_QR_DECA_PAPEL,
    "foto_qr_ilegible": "Una foto se ha descartado: no se lee su QR «DeCA». Repítela más cerca y súbela aparte.",
    "deca_papel": ("Un albarán con el DeCA del cargador queda fuera de este DeCA: su QR no se ha podido leer. "
                   "Guarda el albarán original y entrégalo en oficina para archivarlo como DeCA."),
    "creado": "Ficha creada.",
    "actualizado": "Ficha actualizada.",
    "baja": "Ficha dada de baja.",
    "reactivado": "Ficha reactivada.",
    "pin": "PIN cambiado.",
    "desvinculado": "Telegram desvinculado: el usuario deja de recibir avisos en ese chat.",
    "sin_telegram": "Ese usuario no tenía Telegram vinculado: no se ha cambiado nada.",
}


class NoAutenticado(Exception):
    """Sin sesión válida: el manejador redirige a /login?next=…"""


class Prohibido(Exception):
    """Sesión válida pero sin permiso para la ruta (p. ej. conductor en una ficha)."""


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_conn(settings: Settings = Depends(get_settings)) -> Iterator[sqlite3.Connection]:
    conn = db.connect(settings)
    try:
        yield conn
    finally:
        conn.close()


async def leer_form(request: Request) -> AsyncIterator[FormData]:
    """Formulario completo (incluidos ficheros); se resuelve en el bucle y la ruta puede ser síncrona. Se cierra al
    acabar la petición: los ficheros subidos son temporales y, sin cerrar, quedan abiertos hasta el recolector."""
    form = await request.form()
    try:
        yield form
    finally:
        await form.close()


def usuario_opcional(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Usuario | None:
    datos = auth.leer_sesion(request.cookies.get(COOKIE_SESION), settings)
    if datos is None:
        return None
    try:
        usuario = fichas.obtener_usuario(conn, datos["uid"])
    except fichas.FichaNoEncontrada:
        return None
    if not usuario.activo or datos.get("v", 0) != usuario.sesion_version:
        return None
    request.state.usuario = usuario  # para las páginas de error
    return usuario


def usuario_actual(usuario: Usuario | None = Depends(usuario_opcional)) -> Usuario:
    if usuario is None:
        raise NoAutenticado()
    return usuario


def requiere_oficina(usuario: Usuario = Depends(usuario_actual)) -> Usuario:
    if usuario.rol != "oficina":
        raise Prohibido()
    return usuario


def texto(datos: FormData, campo: str) -> str:
    """Campo de texto del formulario sin espacios en los extremos (vacío si falta o es un fichero)."""
    valor = datos.get(campo, "")
    return valor.strip() if isinstance(valor, str) else ""


_ID_MAX = 2**63 - 1  # el INTEGER más grande de SQLite


def id_o_none(texto: str) -> int | None:
    """Id tecleado o de un formulario; None si no son solo cifras ASCII («²» es ``isdigit``) o no cabe en SQLite."""
    if not (texto.isascii() and texto.isdigit()):
        return None
    numero = int(texto)
    return numero if numero <= _ID_MAX else None


def redir(url: str, msg: str | None = None) -> RedirectResponse:
    """303 a ``url``, con el código del mensaje flash si lo hay."""
    return RedirectResponse(f"{url}?msg={msg}" if msg else url, status_code=303)


def puede_ver(usuario: Usuario, deca: Deca) -> bool:
    """Oficina ve todo; un conductor solo lo asignado a él o creado por él."""
    return usuario.rol == "oficina" or usuario.id in (deca.conductor_id, deca.creado_por)


def _fecha(valor: Any) -> str:
    if valor is None or valor == "":
        return ""
    return valor.strftime("%d/%m/%Y") if hasattr(valor, "strftime") else str(valor)


def crear_templates(app_nombre: str, zona: str) -> Jinja2Templates:
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True)
    env.globals["APP_NOMBRE"] = app_nombre  # Settings.app_nombre: títulos y cabecera
    env.filters["hora"] = lambda v: fmt_madrid(v, zona) if v else ""  # Settings.zona_horaria, como el PDF
    env.filters["fecha"] = _fecha
    env.filters["peso"] = fmt_peso
    env.globals["ESTADOS"] = ESTADOS
    env.globals["VALIDACION"] = VALIDACION
    env.globals["ESTADOS_MODIFICABLES"] = ESTADOS_MODIFICABLES
    env.globals["ESTADOS_ANULABLES"] = ESTADOS_ANULABLES
    env.globals["ESTADOS_FINALIZADOS"] = ESTADOS_FINALIZADOS
    # Huella de app.js + app.css para la URL (?v=): Cloudflare los cachea 4 h y sin esto un deploy
    # no llega a los móviles hasta que caduca la copia
    estaticos = TEMPLATES_DIR.with_name("static")
    env.globals["ESTATICOS_V"] = hashlib.sha256(
        b"".join((estaticos / f).read_bytes() for f in ("app.js", "app.css"))).hexdigest()[:10]
    return Jinja2Templates(env=env)


def render(
    request: Request,
    plantilla: str,
    contexto: dict[str, Any] | None = None,
    status_code: int = 200,
    usuario: Usuario | None = None,
) -> HTMLResponse:
    """Pinta una plantilla con el contexto común (ajustes, usuario, mensaje flash)."""
    settings: Settings = request.app.state.settings
    ctx: dict[str, Any] = {
        "settings": settings,
        "usuario": usuario,
        "msg": MENSAJES.get(request.query_params.get("msg", "")),
    }
    ctx.update(contexto or {})
    resp = request.app.state.templates.TemplateResponse(request, plantilla, ctx, status_code=status_code)
    # HTML con sesión: que ni el navegador ni el service worker lo guarden
    resp.headers["Cache-Control"] = "no-store"
    return resp

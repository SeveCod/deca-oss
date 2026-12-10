"""Login con usuario + PIN, logout y redirección de la raíz según el rol."""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response

from deca import auth
from deca.config import Settings
from deca.limite import VentanaIntentos
from deca.models import Usuario
from deca.services import auditoria, fichas
from deca.tiempo import ahora_utc, iso_utc
from deca.web.deps import COOKIE_SESION, get_conn, get_settings, render, usuario_actual, usuario_opcional

log = logging.getLogger("deca.web")
router = APIRouter()

# Freno de fuerza bruta (PIN de 4 a 12 cifras): fallos por usuario + IP y, para quien rota de IP, por usuario.
# Es un retardo de VENTANA_LOGIN_S, no un bloqueo. El freno por usuario no se aplica desde un dispositivo donde ese
# usuario ya entró (cookie firmada, ``auth.crear_dispositivo``): un tercero que conozca el usuario no le impide
# entrar desde su móvil. Cuando salta, queda en la auditoría (``login_frenado``) y la vigilancia avisa a oficina.
# La IP es la del cliente si FORWARDED_ALLOW_IPS apunta al proxy; si no, la del proxy (y el límite por IP
# equivale al de usuario).
MAX_LOGIN_USUARIO_IP = 5
MAX_LOGIN_USUARIO = 20
VENTANA_LOGIN_S = 900.0
_fallos_usuario_ip = VentanaIntentos(MAX_LOGIN_USUARIO_IP, VENTANA_LOGIN_S)
_fallos_usuario = VentanaIntentos(MAX_LOGIN_USUARIO, VENTANA_LOGIN_S)
COOKIE_DISPOSITIVO = "deca_dispositivo"


def reiniciar_limite_login() -> None:
    _fallos_usuario_ip.reiniciar()
    _fallos_usuario.reiniciar()


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _destino_seguro(siguiente: str | None) -> str | None:
    """Solo rutas locales: evita redirecciones abiertas (``//otro.com``, ``/\\otro.com``)."""
    if siguiente and siguiente.startswith("/") and not siguiente.startswith(("//", "/\\")):
        return siguiente
    return None


def _inicio(usuario: Usuario) -> str:
    return "/decas" if usuario.rol == "oficina" else "/conductor"


@router.get("/login")
def login_form(
    request: Request, next: str = "", usuario: Usuario | None = Depends(usuario_opcional)
) -> Response:
    if usuario is not None:
        return RedirectResponse(_destino_seguro(next) or _inicio(usuario), status_code=303)
    return render(request, "login.html", {"next": next, "error": None, "login": ""})


@router.post("/login")
def login(
    request: Request,
    usuario: str = Form(""),
    pin: str = Form(""),
    next: str = Form(""),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    clave = usuario.strip().lower()[:40]
    clave_ip = f"{clave}|{_ip(request)}"
    ahora = time.monotonic()
    conocido = auth.usuario_del_dispositivo(request.cookies.get(COOKIE_DISPOSITIVO), settings) == clave
    # El intento se reserva ANTES de verificar el PIN: con peticiones simultáneas no se comprueban más PIN que el
    # límite. Si el PIN es bueno, la plaza se devuelve.
    reservado_ip = _fallos_usuario_ip.reservar(clave_ip, ahora)
    reservado_usuario = conocido or (reservado_ip and _fallos_usuario.reservar(clave, ahora))
    if not (reservado_ip and reservado_usuario):
        if reservado_ip:
            _fallos_usuario_ip.liberar(clave_ip, ahora)
            _anotar_frenado(conn, clave)  # el de usuario + IP es el propio teclear mal; este, varias IP
        log.warning("Login frenado para %r: demasiados intentos fallidos", clave)
        return render(
            request, "login.html",
            {"next": next, "error": "Demasiados intentos. Espera 15 minutos y vuelve a probar.", "login": usuario},
            status_code=429,
        )
    u = auth.autenticar(conn, usuario, pin)
    if u is None:
        log.info("Login fallido para %r", clave)
        return render(
            request, "login.html",
            {"next": next, "error": "Usuario o PIN incorrectos.", "login": usuario},
            status_code=401,
        )
    _fallos_usuario_ip.liberar(clave_ip, ahora)
    if not conocido:
        _fallos_usuario.liberar(clave, ahora)
    log.info("Login de %s (%s)", u.usuario, u.rol)
    resp = RedirectResponse(_destino_seguro(next) or _inicio(u), status_code=303)
    resp.set_cookie(
        COOKIE_SESION,
        auth.crear_sesion(u, settings),
        max_age=settings.sesion_dias * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.base_url.startswith("https"),
        path="/",
    )
    resp.set_cookie(
        COOKIE_DISPOSITIVO,
        auth.crear_dispositivo(u, settings),
        max_age=auth.DIAS_DISPOSITIVO * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.base_url.startswith("https"),
        path="/login",
    )
    return resp


def _anotar_frenado(conn: sqlite3.Connection, clave: str) -> None:
    """Una línea de auditoría por usuario y ventana, solo si el usuario existe: la vigilancia la convierte en aviso
    a oficina y nadie puede llenar la auditoría (append-only) probando nombres inventados."""
    if fichas.obtener_usuario_por_login(conn, clave) is None:
        return
    reciente = conn.execute(
        "SELECT 1 FROM auditoria WHERE accion = ? AND json_extract(despues_json, '$.usuario') = ?"
        " AND fecha_hora >= ?",
        (auditoria.ACCION_LOGIN_FRENADO, clave, iso_utc(ahora_utc() - timedelta(seconds=VENTANA_LOGIN_S))),
    ).fetchone()
    if reciente is None:
        auditoria.registrar(conn, deca_id=None, accion=auditoria.ACCION_LOGIN_FRENADO, usuario=None, antes=None,
                            despues={"usuario": clave})


@router.post("/logout")
def logout(
    usuario: Usuario | None = Depends(usuario_opcional), conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    if usuario is not None:
        auth.revocar_sesiones(conn, usuario.id)  # una cookie copiada deja de valer también
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE_SESION, path="/")
    return resp


@router.get("/")
def raiz(usuario: Usuario = Depends(usuario_actual)) -> Response:
    return RedirectResponse(_inicio(usuario), status_code=303)

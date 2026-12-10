"""Fichas fijas (solo oficina): cargadores, vehículos y usuarios. Alta, edición, baja y reactivación.

Un formulario genérico (``fichas/form.html``) pinta los campos descritos en cada ruta; los errores
de validación (``FichaError``, ``DuplicadoError``) vuelven al formulario con el mensaje.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import Response
from starlette.datastructures import FormData

from deca.models import Cargador, Usuario
from deca.services import auditoria, fichas
from deca.web.deps import (
    get_conn,
    id_o_none,
    leer_form,
    redir,
    render,
    requiere_oficina,
    texto,
)

log = logging.getLogger("deca.web")
router = APIRouter()

TIPOS_VEHICULO = [("tractora", "Tractora"), ("semirremolque", "Semirremolque"), ("rigido", "Rígido")]
ROLES = [("conductor", "Conductor"), ("oficina", "Oficina")]


def _form(
    request: Request, usuario: Usuario, *, titulo: str, accion: str, volver: str,
    campos: list[dict[str, Any]], error: str | None = None, extra: str | None = None,
    telegram: dict[str, str | None] | None = None, enlace: dict[str, str | None] | None = None,
) -> Response:
    return render(
        request, "fichas/form.html",
        {"titulo": titulo, "accion": accion, "volver": volver, "campos": campos, "error": error, "extra": extra,
         "telegram": telegram, "enlace": enlace},
        status_code=422 if error else 200, usuario=usuario,
    )


def _auditar(
    conn: sqlite3.Connection, usuario: Usuario, accion: str, tabla: str, ficha_id: int, antes: dict[str, Any] | None
) -> None:
    auditoria.registrar_ficha(conn, accion=accion, usuario=usuario, tabla=tabla, ficha_id=ficha_id, antes=antes)


def _rutas_baja(
    tipo: str, parametro: str, baja: Callable[[sqlite3.Connection, int], object],
    reactivar: Callable[[sqlite3.Connection, int], object], *, no_a_si_mismo: bool = False,
) -> None:
    """``POST /{tipo}/{id}/baja`` y ``/reactivar``. Paths literales por tipo: una ruta genérica
    ``/{tipo}/{id}/{accion}`` sombrearía otras (Starlette no prueba la siguiente tras un 422).
    ``parametro`` conserva el nombre del id en la ruta (sale en el 422 de un id no numérico)."""

    @router.post(f"/{tipo}/{{{parametro}}}/baja", name=f"{tipo}_baja")
    def _baja(
        ficha_id: int = Path(alias=parametro), usuario: Usuario = Depends(requiere_oficina),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        if no_a_si_mismo and ficha_id == usuario.id:
            return redir(f"/{tipo}", "transicion")
        antes = auditoria.instantanea_ficha(conn, tipo, ficha_id)
        baja(conn, ficha_id)
        _auditar(conn, usuario, f"baja_{tipo}", tipo, ficha_id, antes)
        return redir(f"/{tipo}", "baja")

    @router.post(f"/{tipo}/{{{parametro}}}/reactivar", name=f"{tipo}_reactivar")
    def _reactivar(
        ficha_id: int = Path(alias=parametro), usuario: Usuario = Depends(requiere_oficina),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        antes = auditoria.instantanea_ficha(conn, tipo, ficha_id)
        reactivar(conn, ficha_id)
        _auditar(conn, usuario, f"reactivar_{tipo}", tipo, ficha_id, antes)
        return redir(f"/{tipo}", "reactivado")


# ---------------------------------------------------------------- cargadores


def _campos_cargador(v: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"nombre": "razon_social", "etiqueta": "Razón social", "valor": v.get("razon_social", ""), "requerido": True},
        {"nombre": "nif", "etiqueta": "NIF", "valor": v.get("nif", ""), "requerido": True},
        {"nombre": "domicilio", "etiqueta": "Domicilio", "valor": v.get("domicilio", ""), "requerido": True},
        {"nombre": "email", "etiqueta": "Email (opcional)", "valor": v.get("email") or "", "tipo": "email"},
    ]


@router.get("/cargadores")
def cargadores(
    request: Request, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    lista = fichas.listar_cargadores(conn, solo_activos=False)
    return render(request, "fichas/cargadores.html", {"lista": lista}, usuario=usuario)


@router.get("/cargadores/nuevo")
def cargador_nuevo_form(request: Request, usuario: Usuario = Depends(requiere_oficina)) -> Response:
    return _form(request, usuario, titulo="Nuevo cargador", accion="/cargadores/nuevo",
                 volver="/cargadores", campos=_campos_cargador({}))


@router.post("/cargadores/nuevo")
def cargador_nuevo(
    request: Request, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    v = {k: texto(datos, k) for k in ("razon_social", "nif", "domicilio", "email")}
    try:
        nuevo = fichas.crear_cargador(conn, **v)
    except fichas.FichaError as e:
        return _form(request, usuario, titulo="Nuevo cargador", accion="/cargadores/nuevo",
                     volver="/cargadores", campos=_campos_cargador(v), error=str(e))
    _auditar(conn, usuario, "crear_cargadores", "cargadores", nuevo.id, None)
    return redir("/cargadores", "creado")


@router.get("/cargadores/{cargador_id}/editar")
def cargador_editar_form(
    request: Request, cargador_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    c = fichas.obtener_cargador(conn, cargador_id)
    return _form(request, usuario, titulo=f"Editar cargador {c.razon_social}",
                 accion=f"/cargadores/{cargador_id}/editar", volver="/cargadores",
                 campos=_campos_cargador(c.model_dump()), enlace=_enlace(request, c))


def _enlace(request: Request, c: Cargador) -> dict[str, str | None]:
    base = request.app.state.settings.base_url.rstrip("/")
    return {"url": f"{base}/c/{c.enlace_token}" if c.enlace_token else None,
            "renovar": f"/cargadores/{c.id}/enlace", "revocar": f"/cargadores/{c.id}/enlace/revocar"}


@router.post("/cargadores/{cargador_id}/enlace")
def cargador_enlace(
    cargador_id: int, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    """Crea o renueva el enlace privado del cargador a sus DeCA (art. 8); el anterior deja de valer."""
    antes = auditoria.instantanea_ficha(conn, "cargadores", cargador_id)
    fichas.renovar_enlace_cargador(conn, cargador_id)
    _auditar(conn, usuario, "renovar_enlace_cargadores", "cargadores", cargador_id, antes)
    log.info("Enlace del cargador %s renovado por %s", cargador_id, usuario.usuario)
    return redir(f"/cargadores/{cargador_id}/editar", "actualizado")


@router.post("/cargadores/{cargador_id}/enlace/revocar")
def cargador_enlace_revocar(
    cargador_id: int, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    antes = auditoria.instantanea_ficha(conn, "cargadores", cargador_id)
    fichas.revocar_enlace_cargador(conn, cargador_id)
    _auditar(conn, usuario, "revocar_enlace_cargadores", "cargadores", cargador_id, antes)
    log.info("Enlace del cargador %s revocado por %s", cargador_id, usuario.usuario)
    return redir(f"/cargadores/{cargador_id}/editar", "actualizado")


@router.post("/cargadores/{cargador_id}/editar")
def cargador_editar(
    request: Request, cargador_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    fichas.obtener_cargador(conn, cargador_id)
    antes = auditoria.instantanea_ficha(conn, "cargadores", cargador_id)
    v = {k: texto(datos, k) for k in ("razon_social", "nif", "domicilio", "email")}
    try:
        fichas.actualizar_cargador(conn, cargador_id, **v)
    except fichas.FichaError as e:
        return _form(request, usuario, titulo="Editar cargador", accion=f"/cargadores/{cargador_id}/editar",
                     volver="/cargadores", campos=_campos_cargador(v), error=str(e))
    _auditar(conn, usuario, "editar_cargadores", "cargadores", cargador_id, antes)
    return redir("/cargadores", "actualizado")


_rutas_baja("cargadores", "cargador_id", fichas.baja_cargador, fichas.reactivar_cargador)


# ---------------------------------------------------------------- vehículos


def _opciones_cargador(conn: sqlite3.Connection, actual: int | None) -> list[tuple[str, str]]:
    cargadores = fichas.listar_cargadores(conn)
    if actual and all(c.id != actual for c in cargadores):
        # Un cargador por defecto dado de baja sigue apareciendo para no perderlo al guardar
        with contextlib.suppress(fichas.FichaNoEncontrada):
            cargadores.append(fichas.obtener_cargador(conn, actual))
    return [("", "— ninguno —")] + [(str(c.id), f"{c.razon_social} · {c.nif}") for c in cargadores]


def _campos_vehiculo(conn: sqlite3.Connection, v: dict[str, Any]) -> list[dict[str, Any]]:
    cargador = str(v.get("cargador_defecto_id") or "")
    return [
        {"nombre": "matricula", "etiqueta": "Matrícula", "valor": v.get("matricula", ""), "requerido": True},
        {"nombre": "tipo", "etiqueta": "Tipo", "valor": v.get("tipo", "tractora"), "opciones": TIPOS_VEHICULO},
        {"nombre": "autorizacion_especial", "etiqueta": "Autorización especial de circulación (si la tiene)",
         "valor": v.get("autorizacion_especial") or ""},
        {"nombre": "cargador_defecto_id", "etiqueta": "Cargador por defecto (se precarga, editable)",
         "valor": cargador, "opciones": _opciones_cargador(conn, id_o_none(cargador))},
        {"nombre": "destino_defecto", "etiqueta": "Destino por defecto (se precarga, editable)",
         "valor": v.get("destino_defecto") or ""},
        {"nombre": "semirremolque_defecto", "etiqueta": "Semirremolque por defecto (se precarga, editable)",
         "valor": v.get("semirremolque_defecto") or ""},
        {"nombre": "carga_util_max_kg",
         "etiqueta": "Carga útil máxima en kg (solo avisa al revisar; vacío = la general)",
         "valor": _kg(v.get("carga_util_max_kg"))},
    ]


def _kg(valor: Any) -> str:
    """La carga útil como se escribió (texto del formulario) o la guardada sin «.0»: 20000.0 → «20000»."""
    return f"{valor:g}" if isinstance(valor, float) else (valor or "")


_CAMPOS_VEHICULO = ("matricula", "tipo", "autorizacion_especial", "cargador_defecto_id", "destino_defecto",
                    "semirremolque_defecto", "carga_util_max_kg")


@router.get("/vehiculos")
def vehiculos(
    request: Request, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    lista = fichas.listar_vehiculos(conn, solo_activos=False)
    cargadores = {c.id: c.razon_social for c in fichas.listar_cargadores(conn, solo_activos=False)}
    return render(request, "fichas/vehiculos.html",
                  {"lista": lista, "tipos": dict(TIPOS_VEHICULO), "cargadores": cargadores}, usuario=usuario)


@router.get("/vehiculos/nuevo")
def vehiculo_nuevo_form(
    request: Request, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    return _form(request, usuario, titulo="Nuevo vehículo", accion="/vehiculos/nuevo",
                 volver="/vehiculos", campos=_campos_vehiculo(conn, {}))


@router.post("/vehiculos/nuevo")
def vehiculo_nuevo(
    request: Request, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    v = {k: texto(datos, k) for k in _CAMPOS_VEHICULO}
    try:
        nuevo = fichas.crear_vehiculo(
            conn, matricula=v["matricula"], tipo=v["tipo"],  # type: ignore[arg-type]  # se valida en el servicio
            autorizacion_especial=v["autorizacion_especial"],
            cargador_defecto_id=id_o_none(v["cargador_defecto_id"]), destino_defecto=v["destino_defecto"],
            semirremolque_defecto=v["semirremolque_defecto"], carga_util_max_kg=v["carga_util_max_kg"],
        )
    except fichas.FichaError as e:
        return _form(request, usuario, titulo="Nuevo vehículo", accion="/vehiculos/nuevo",
                     volver="/vehiculos", campos=_campos_vehiculo(conn, v), error=str(e))
    _auditar(conn, usuario, "crear_vehiculos", "vehiculos", nuevo.id, None)
    return redir("/vehiculos", "creado")


@router.get("/vehiculos/{vehiculo_id}/editar")
def vehiculo_editar_form(
    request: Request, vehiculo_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    veh = fichas.obtener_vehiculo(conn, vehiculo_id)
    return _form(request, usuario, titulo=f"Editar vehículo {veh.matricula}",
                 accion=f"/vehiculos/{vehiculo_id}/editar", volver="/vehiculos",
                 campos=_campos_vehiculo(conn, veh.model_dump()))


@router.post("/vehiculos/{vehiculo_id}/editar")
def vehiculo_editar(
    request: Request, vehiculo_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    fichas.obtener_vehiculo(conn, vehiculo_id)
    antes = auditoria.instantanea_ficha(conn, "vehiculos", vehiculo_id)
    v = {k: texto(datos, k) for k in _CAMPOS_VEHICULO}
    cargador = id_o_none(v["cargador_defecto_id"])
    try:
        fichas.actualizar_vehiculo(
            conn, vehiculo_id, matricula=v["matricula"], tipo=v["tipo"],  # type: ignore[arg-type]
            autorizacion_especial=v["autorizacion_especial"], cargador_defecto_id=cargador,
            quitar_cargador_defecto=cargador is None, destino_defecto=v["destino_defecto"],
            semirremolque_defecto=v["semirremolque_defecto"], carga_util_max_kg=v["carga_util_max_kg"],
        )
    except fichas.FichaError as e:
        return _form(request, usuario, titulo="Editar vehículo", accion=f"/vehiculos/{vehiculo_id}/editar",
                     volver="/vehiculos", campos=_campos_vehiculo(conn, v), error=str(e))
    _auditar(conn, usuario, "editar_vehiculos", "vehiculos", vehiculo_id, antes)
    return redir("/vehiculos", "actualizado")


_rutas_baja("vehiculos", "vehiculo_id", fichas.baja_vehiculo, fichas.reactivar_vehiculo)


# ---------------------------------------------------------------- usuarios


def _opciones_vehiculo(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [("", "— ninguno —")] + [
        (str(v.id), f"{v.matricula} ({v.tipo})")
        for v in fichas.listar_vehiculos(conn) if v.tipo in ("tractora", "rigido")
    ]


def _campos_usuario(conn: sqlite3.Connection, v: dict[str, Any], alta: bool) -> list[dict[str, Any]]:
    campos: list[dict[str, Any]] = [
        {"nombre": "nombre", "etiqueta": "Nombre", "valor": v.get("nombre", ""), "requerido": True},
        {"nombre": "usuario", "etiqueta": "Usuario (para entrar)", "valor": v.get("usuario", ""), "requerido": True},
        {"nombre": "rol", "etiqueta": "Rol", "valor": v.get("rol", "conductor"), "opciones": ROLES},
        {"nombre": "vehiculo_habitual_id", "etiqueta": "Vehículo habitual",
         "valor": str(v.get("vehiculo_habitual_id") or ""), "opciones": _opciones_vehiculo(conn)},
    ]
    if alta:
        campos.append({"nombre": "pin", "etiqueta": "PIN inicial (4 a 12 cifras)", "valor": "",
                       "tipo": "password", "requerido": True, "numerico": True})
    return campos


def _telegram(conn: sqlite3.Connection, usuario_id: int) -> dict[str, str | None]:
    """Estado de Telegram para la ficha: chat vinculado o código de vinculación."""
    u = fichas.obtener_usuario(conn, usuario_id)
    return {
        "chat": u.telegram_chat_id,
        "codigo": None if u.telegram_chat_id else fichas.obtener_o_crear_codigo_telegram(conn, usuario_id),
        "desvincular": f"/usuarios/{usuario_id}/telegram/desvincular",
    }


def _form_usuario(
    request: Request, usuario: Usuario, conn: sqlite3.Connection, usuario_id: int, *, titulo: str,
    v: dict[str, Any], error: str | None = None,
) -> Response:
    """Ficha de edición de un usuario, con el cambio de PIN y el estado de Telegram."""
    return _form(request, usuario, titulo=titulo, accion=f"/usuarios/{usuario_id}/editar", volver="/usuarios",
                 campos=_campos_usuario(conn, v, alta=False), error=error, extra=f"/usuarios/{usuario_id}/pin",
                 telegram=_telegram(conn, usuario_id))


@router.get("/usuarios")
def usuarios(
    request: Request, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    lista = fichas.listar_usuarios(conn, solo_activos=False)
    matriculas = {v.id: v.matricula for v in fichas.listar_vehiculos(conn, solo_activos=False)}
    return render(request, "fichas/usuarios.html", {"lista": lista, "matriculas": matriculas}, usuario=usuario)


@router.get("/usuarios/nuevo")
def usuario_nuevo_form(
    request: Request, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    return _form(request, usuario, titulo="Nuevo usuario", accion="/usuarios/nuevo",
                 volver="/usuarios", campos=_campos_usuario(conn, {}, alta=True))


@router.post("/usuarios/nuevo")
def usuario_nuevo(
    request: Request, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    v = {k: texto(datos, k) for k in ("nombre", "usuario", "rol", "vehiculo_habitual_id", "pin")}
    try:
        nuevo = fichas.crear_usuario(
            conn, nombre=v["nombre"], usuario=v["usuario"], pin=v["pin"], rol=v["rol"],  # type: ignore[arg-type]
            vehiculo_habitual_id=id_o_none(v["vehiculo_habitual_id"]),
        )
    except fichas.FichaError as e:
        return _form(request, usuario, titulo="Nuevo usuario", accion="/usuarios/nuevo",
                     volver="/usuarios", campos=_campos_usuario(conn, v, alta=True), error=str(e))
    _auditar(conn, usuario, "crear_usuarios", "usuarios", nuevo.id, None)
    return redir("/usuarios", "creado")


@router.get("/usuarios/{usuario_id}/editar")
def usuario_editar_form(
    request: Request, usuario_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    u = fichas.obtener_usuario(conn, usuario_id)
    return _form_usuario(request, usuario, conn, usuario_id, titulo=f"Editar usuario {u.usuario}", v=u.model_dump())


@router.post("/usuarios/{usuario_id}/editar")
def usuario_editar(
    request: Request, usuario_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    fichas.obtener_usuario(conn, usuario_id)
    antes = auditoria.instantanea_ficha(conn, "usuarios", usuario_id)
    v = {k: texto(datos, k) for k in ("nombre", "usuario", "rol", "vehiculo_habitual_id")}
    vehiculo = id_o_none(v["vehiculo_habitual_id"])
    try:
        if usuario_id == usuario.id and v["rol"] != "oficina":
            raise fichas.FichaError("No puedes quitarte a ti mismo el rol de oficina")
        fichas.actualizar_usuario(
            conn, usuario_id, nombre=v["nombre"], usuario=v["usuario"], rol=v["rol"],  # type: ignore[arg-type]
            vehiculo_habitual_id=vehiculo, quitar_vehiculo_habitual=vehiculo is None,
        )
    except fichas.FichaError as e:
        return _form_usuario(request, usuario, conn, usuario_id, titulo="Editar usuario", v=v, error=str(e))
    _auditar(conn, usuario, "editar_usuarios", "usuarios", usuario_id, antes)
    return redir("/usuarios", "actualizado")


@router.post("/usuarios/{usuario_id}/pin")
def usuario_pin(
    request: Request, usuario_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), datos: FormData = Depends(leer_form),
) -> Response:
    u = fichas.obtener_usuario(conn, usuario_id)
    try:
        fichas.cambiar_pin(conn, usuario_id, texto(datos, "pin"))
    except fichas.FichaError as e:
        return _form_usuario(request, usuario, conn, usuario_id, titulo=f"Editar usuario {u.usuario}",
                             v=u.model_dump(), error=str(e))
    _auditar(conn, usuario, "cambiar_pin_usuarios", "usuarios", usuario_id, None)  # nunca el PIN ni su hash
    log.info("PIN de %s cambiado por %s", u.usuario, usuario.usuario)
    return redir("/usuarios", "pin")


@router.post("/usuarios/{usuario_id}/telegram/desvincular")
def usuario_telegram_desvincular(
    usuario_id: int, usuario: Usuario = Depends(requiere_oficina), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    if fichas.obtener_usuario(conn, usuario_id).telegram_chat_id is None:
        return redir(f"/usuarios/{usuario_id}/editar", "sin_telegram")
    antes = auditoria.instantanea_ficha(conn, "usuarios", usuario_id)
    u = fichas.desvincular_telegram(conn, usuario_id)
    _auditar(conn, usuario, "desvincular_telegram_usuarios", "usuarios", usuario_id, antes)
    log.info("Telegram de %s desvinculado por %s", u.usuario, usuario.usuario)
    return redir(f"/usuarios/{usuario_id}/editar", "desvinculado")


_rutas_baja("usuarios", "usuario_id", fichas.baja_usuario, fichas.reactivar_usuario, no_a_si_mismo=True)

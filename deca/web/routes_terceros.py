"""DeCA de terceros por HTTP: escáner del conductor, API de importación, listado, detalle,
copia del PDF y QR original, y asignación de conductor (oficina).

Todo con sesión. La copia del PDF del tercero nunca es pública: la URL que vale en inspección es la del
tercero (la del QR original que se enseña aquí).
"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, BackgroundTasks, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from starlette.datastructures import FormData

from deca.config import Settings
from deca.models import DecaTercero, Usuario
from deca.services import decas, fichas, notificaciones, qr, telegram, terceros
from deca.web.deps import (
    Prohibido,
    get_conn,
    get_settings,
    id_o_none,
    leer_form,
    redir,
    render,
    usuario_actual,
)

log = logging.getLogger("deca.web")
router = APIRouter()

MAX_BYTES_FOTO = 20 * 1024 * 1024


class PeticionImportar(BaseModel):
    url: str


def _visible(conn: sqlite3.Connection, tercero_id: int, usuario: Usuario) -> DecaTercero:
    t = terceros.obtener(conn, tercero_id)
    if not terceros.puede_ver(usuario, t):
        raise decas.NoEncontrado(f"DeCA de tercero {tercero_id} no visible para {usuario.usuario}")
    return t


def _respuesta(res: terceros.ResultadoImportacion) -> JSONResponse:
    t = res.tercero
    env = t.envios[0] if t.envios else None
    return JSONResponse({
        "ok": True,
        "nuevo": res.nuevo,
        "cambiado": res.cambiado,
        "id": t.id,
        "estado": t.validacion_estado,
        "emisor": t.cargador,
        "ruta": f"{env.origen or '?'} → {env.destino or '?'}" if env else None,
        "avisos": t.avisos,
        "detalle": f"/terceros/{t.id}",
    })


def _importar(conn: sqlite3.Connection, settings: Settings, usuario: Usuario, url: str,
              background: BackgroundTasks) -> JSONResponse:
    # La cola ya tiene el aviso (también el urgente si falla): se envía después de responder
    background.add_task(telegram.procesar_cola_en_segundo_plano, settings)
    try:
        res = terceros.importar_desde_url(conn, settings, usuario, url)
    except terceros.DescargaFallida as e:
        return JSONResponse({"ok": False, "motivo": str(e), "telefono": settings.oficina_telefono},
                            status_code=422)
    return _respuesta(res)


# ---------------------------------------------------------------- escáner y API


@router.get("/conductor/escanear")
def escanear(request: Request, usuario: Usuario = Depends(usuario_actual)) -> Response:
    return render(request, "conductor/escanear.html", {}, usuario=usuario)


@router.post("/api/terceros/importar")
def api_importar(
    cuerpo: PeticionImportar, background: BackgroundTasks,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """URL leída por el escáner o pegada a mano."""
    return _importar(conn, settings, usuario, cuerpo.url, background)


@router.post("/api/terceros/importar-foto")
def api_importar_foto(
    background: BackgroundTasks,
    foto: UploadFile = File(...),
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """Alternativa si el escáner en vivo falla: el servidor busca el QR en la foto (zxing-cpp)."""
    datos = foto.file.read(MAX_BYTES_FOTO + 1)
    if len(datos) > MAX_BYTES_FOTO:
        return JSONResponse({"ok": False, "motivo": "La foto pasa de 20 MB."}, status_code=413)
    background.add_task(telegram.procesar_cola_en_segundo_plano, settings)
    res = terceros.importar_desde_foto(conn, settings, usuario, datos, avisar_fallo=True)
    if res.tercero is not None:
        return _respuesta(res.tercero)
    if not res.es_imagen:
        return JSONResponse({"ok": False, "motivo": "El fichero no es una foto (JPEG o PNG): haz la foto con la"
                                                    " cámara y vuelve a probar."}, status_code=422)
    if res.motivo_sin_deca is not None:
        return JSONResponse({"ok": False, "motivo": res.motivo_sin_deca, "telefono": settings.oficina_telefono},
                            status_code=422)
    return JSONResponse({"ok": False, "motivo": "No encuentro un QR con enlace en la foto. Acércate y "
                                                "que salga entero y enfocado."}, status_code=422)


# ---------------------------------------------------------------- listado y detalle


@router.get("/terceros")
def listado(
    request: Request,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    lista = terceros.listar(conn, conductor_id=None if usuario.rol == "oficina" else usuario.id)
    conductores = {u.id: u.nombre for u in fichas.listar_usuarios(conn, solo_activos=False)}
    avisos_fallidos = notificaciones.con_error(conn) if usuario.rol == "oficina" else []
    return render(request, "terceros/lista.html",
                  {"lista": lista, "conductores": conductores, "avisos_fallidos": avisos_fallidos},
                  usuario=usuario)


@router.get("/terceros/{tercero_id}")
def detalle(
    request: Request, tercero_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    t = _visible(conn, tercero_id, usuario)
    conductores = fichas.listar_usuarios(conn, rol="conductor") if usuario.rol == "oficina" else []
    conductor = fichas.obtener_usuario(conn, t.conductor_id) if t.conductor_id else None
    guardado_por = fichas.obtener_usuario(conn, t.guardado_por)
    return render(request, "terceros/detalle.html",
                  {"t": t, "conductores": conductores, "conductor": conductor, "guardado_por": guardado_por,
                   "movil": usuario.rol == "conductor"}, usuario=usuario)


@router.get("/terceros/{tercero_id}/pdf")
def pdf(
    tercero_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    t = _visible(conn, tercero_id, usuario)
    if not t.ruta_pdf or not (settings.data_dir / t.ruta_pdf).is_file():
        raise decas.NoEncontrado(f"Copia del DeCA de tercero {tercero_id} no disponible")
    return FileResponse(settings.data_dir / t.ruta_pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="deca-tercero-{t.id}.pdf"',
                                 "Cache-Control": "private, no-store"})


@router.get("/terceros/{tercero_id}/qr.png")
def qr_original(
    tercero_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    """QR con la URL del tercero (la oficial), no con una nuestra."""
    t = _visible(conn, tercero_id, usuario)
    if not t.url_origen:
        raise decas.NoEncontrado(f"DeCA de tercero {tercero_id} sin URL original")
    return Response(qr.qr_png(t.url_origen), media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.post("/terceros/{tercero_id}/conductor")
def asignar(
    tercero_id: int, background: BackgroundTasks,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
    datos: FormData = Depends(leer_form),
) -> Response:
    if usuario.rol != "oficina":
        raise Prohibido()
    terceros.obtener(conn, tercero_id)
    valor = datos.get("conductor_id")
    conductor_id = id_o_none(valor) if isinstance(valor, str) else None
    if conductor_id is not None and fichas.obtener_usuario(conn, conductor_id).rol != "conductor":
        conductor_id = None
    terceros.asignar_conductor(conn, settings, tercero_id, conductor_id, usuario)
    background.add_task(telegram.procesar_cola_en_segundo_plano, settings)
    return redir(f"/terceros/{tercero_id}", "actualizado")

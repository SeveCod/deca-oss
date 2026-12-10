"""DeCA por HTTP: listado, alta (foto o manual), edición del borrador, generar, detalle, transiciones,
modificación con motivo, anulación y foto original.

Detalle importante del dominio: ``decas.cargador_id`` es obligatorio (NOT NULL), así que un borrador
recién creado sin cargador reconocido lleva el primer cargador activo como valor provisional. El
formulario no lo preselecciona hasta que alguien guarda el borrador (hay una línea
``actualizar_borrador`` en la auditoría) o la foto sugiere uno: la persona tiene que elegirlo.

Excepción: la regla del vehículo (``vehiculos.cargador_defecto_id`` / ``destino_defecto``, esquema v2;
``semirremolque_defecto``, v7, se precarga igual que el destino).
Si la tractora del borrador tiene cargador por defecto, ese cargador cuenta como elegido y se
preselecciona (gana a la sugerencia de la foto); si tiene destino por defecto, cada envío sin destino
lo lleva (nunca pisa el destino leído).

Un DeCA por viaje: cada foto es un albarán y su línea de envío lleva el nº de albarán y la confianza
de su propia lectura (``captura.lecturas_por_foto``). Todo sigue siendo editable y el cliente reaplica la
regla al cambiar de tractora sin pisar una elección manual (``static/app.js``).
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import FormData, UploadFile

from deca.config import Settings
from deca.extraccion import ExtraccionResult, plazo_lectura
from deca.models import Cargador, Deca, DecaForm, Envio, EnvioForm, Usuario
from deca.services import auditoria, captura, coherencia, decas, fichas, publicacion, telegram, terceros
from deca.services.captura import hoy_madrid, regla_vehiculo, sugerir_cargador
from deca.web.deps import (
    ESTADOS,
    Prohibido,
    get_conn,
    get_settings,
    id_o_none,
    leer_form,
    puede_ver,
    redir,
    render,
    requiere_oficina,
    texto,
    usuario_actual,
)

log = logging.getLogger("deca.web")
router = APIRouter()

LIMITE_LISTADO = 50


# ---------------------------------------------------------------- utilidades


def _obtener_visible(conn: sqlite3.Connection, deca_id: int, usuario: Usuario) -> tuple[Deca, list[Envio], Cargador]:
    deca, envios, cargador = decas.obtener(conn, deca_id)
    if not puede_ver(usuario, deca):
        # Mismo 404 que si no existiera: no se revela qué ids hay
        raise decas.NoEncontrado(f"DeCA {deca_id} no visible para {usuario.usuario}")
    return deca, envios, cargador


def _lista(datos: FormData, campo: str) -> list[str]:
    return [v.strip() if isinstance(v, str) else "" for v in datos.getlist(campo)]


# ---------------------------------------------------------------- formulario del DeCA


@dataclass
class Valores:
    """Lo que pinta el formulario, venga de la BD o de un POST con errores."""

    cargador_id: int | None = None
    fecha_transporte: str = ""
    matricula_tractora: str = ""
    matricula_semirremolque: str = ""
    autorizacion_especial: str = ""
    observaciones: str = ""
    conductor_id: int | None = None
    envios: list[dict[str, Any]] = field(default_factory=list)
    motivo: str = ""
    # Última foto del borrador al pintar el formulario (captura.guardar_formulario); None si el POST no la
    # trae (página abierta antes de existir el campo): entonces no se añade nada
    ultima_foto: int | None = None


_CAMPOS_ENVIO = tuple(EnvioForm.model_fields)


def _envio_de_fila(fila: dict[str, Any]) -> EnvioForm:
    """Línea de envío desde una fila del formulario; ``ValueError`` si el peso no es un número."""
    return EnvioForm(
        origen=fila["origen"], destino=fila["destino"], naturaleza=fila["naturaleza"],
        peso_kg=fila["peso_kg"] or None, magnitud_alternativa=fila["magnitud_alternativa"],
        foto_id=id_o_none(fila["foto_id"]), numero_albaran=fila["numero_albaran"],
        hora_carga=fila["hora_carga"],
    )


def _valores_desde_bd(deca: Deca, envios: list[Envio], cargador_id: int | None) -> Valores:
    """Valores del formulario desde la BD; sin envíos, una línea vacía para rellenar."""
    return Valores(
        cargador_id=cargador_id,
        fecha_transporte=deca.fecha_transporte.isoformat(),
        matricula_tractora=deca.matricula_tractora,
        matricula_semirremolque=deca.matricula_semirremolque or "",
        autorizacion_especial=deca.autorizacion_especial or "",
        observaciones=deca.observaciones or "",
        conductor_id=deca.conductor_id,
        envios=[
            {
                "origen": e.origen, "destino": e.destino, "naturaleza": e.naturaleza,
                "peso_kg": "" if e.peso_kg is None else f"{e.peso_kg:g}",
                "magnitud_alternativa": e.magnitud_alternativa or "",
                "foto_id": "" if e.foto_id is None else str(e.foto_id),
                "numero_albaran": e.numero_albaran or "",
                "hora_carga": e.hora_carga or "",
            }
            for e in envios
        ] or [dict.fromkeys(_CAMPOS_ENVIO, "")],
    )


def _leer_formulario(datos: FormData, usuario: Usuario) -> tuple[Valores, DecaForm | None, list[str]]:
    """Parsea el POST del formulario. Devuelve los valores (para repintar), el ``DecaForm`` si se pudo
    construir y los errores de formato (cargador sin elegir, fecha ilegible, peso no numérico)."""
    errores: list[str] = []
    v = Valores(
        fecha_transporte=texto(datos, "fecha_transporte"),
        matricula_tractora=texto(datos, "matricula_tractora"),
        matricula_semirremolque=texto(datos, "matricula_semirremolque"),
        autorizacion_especial=texto(datos, "autorizacion_especial"),
        observaciones=texto(datos, "observaciones"),
        motivo=texto(datos, "motivo"),
        ultima_foto=id_o_none(texto(datos, "ultima_foto")),
    )
    v.cargador_id = id_o_none(texto(datos, "cargador_id"))
    if v.cargador_id is None:
        errores.append("Elige el cargador contractual de la lista")
    conductor = id_o_none(texto(datos, "conductor_id"))
    if usuario.rol == "oficina" and conductor is not None:
        v.conductor_id = conductor

    columnas = {c: _lista(datos, f"envio_{c}") for c in _CAMPOS_ENVIO}
    n = max((len(c) for c in columnas.values()), default=0)
    envios: list[EnvioForm] = []
    for i in range(n):
        fila = {c: (columnas[c][i] if i < len(columnas[c]) else "") for c in columnas}
        if not any(fila[c] for c in _CAMPOS_ENVIO if c != "foto_id"):
            continue  # línea vacía: se ignora
        v.envios.append(fila)
        try:
            envios.append(_envio_de_fila(fila))
        except ValueError:
            errores.append(f"Envío {len(v.envios)}: el peso «{fila['peso_kg']}» no es un número")

    try:
        fecha = date.fromisoformat(v.fecha_transporte)
    except ValueError:
        fecha = None
        errores.append("La fecha de realización del transporte no es válida")

    if v.cargador_id is None or fecha is None or len(envios) != len(v.envios):
        return v, None, errores
    form = DecaForm(
        cargador_id=v.cargador_id, fecha_transporte=fecha, matricula_tractora=v.matricula_tractora,
        matricula_semirremolque=v.matricula_semirremolque, autorizacion_especial=v.autorizacion_especial,
        observaciones=v.observaciones, conductor_id=v.conductor_id, envios=envios,
    )
    return v, form, errores


def _errores_previos(
    conn: sqlite3.Connection, deca: Deca, v: Valores, errores_formato: list[str]
) -> list[str]:
    """Si el formulario no se pudo construir, completa la lista con lo que diría el art. 6 sobre el
    resto de datos (envíos, matrícula) para que la persona lo arregle todo de una vez."""
    envios = []
    for i, e in enumerate(v.envios, start=1):
        try:
            ef = _envio_de_fila(e)
        except ValueError:
            continue
        envios.append(Envio(id=0, deca_id=deca.id, orden=i, **ef.model_dump()))
    provisional = deca.model_copy(update={"matricula_tractora": v.matricula_tractora.strip()})
    cargador = fichas.obtener_cargador(conn, deca.cargador_id)
    extra = [e for e in decas.validar_art6(provisional, envios, cargador)
             if "fecha" not in e.lower() and "cargador" not in e.lower()]
    return errores_formato + [e for e in extra if e not in errores_formato]


def _limite_peso(conn: sqlite3.Connection, settings: Settings, matricula: str | None) -> float | None:
    """Carga útil de la tractora del DeCA; si su ficha no la tiene, la general (``PESO_MAX_CARGA_KG``)."""
    return fichas.carga_util(conn, matricula) or settings.peso_max_carga_kg


def _contexto_form(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, deca: Deca, v: Valores, *,
    modo: str, errores: list[str] | None = None, extraccion: ExtraccionResult | None = None,
    hay_fotos: bool = False, lecturas: dict[int, ExtraccionResult | None] | None = None,
) -> dict[str, Any]:
    cargadores = fichas.listar_cargadores(conn)
    if v.cargador_id and all(c.id != v.cargador_id for c in cargadores):
        # Un cargador dado de baja que ya estaba en el DeCA sigue apareciendo para no perderlo (uno que no
        # existe llega de un formulario manipulado: ya lo dice el error de validación)
        with contextlib.suppress(fichas.FichaNoEncontrada):
            cargadores.append(fichas.obtener_cargador(conn, v.cargador_id))
    vehiculos = fichas.listar_vehiculos(conn)
    confianza: dict[str, str] = {}
    if extraccion is not None and extraccion.error is None:
        confianza = {c: getattr(extraccion, c).confianza for c in ("fecha", "cargador_texto")}
    leidas = {foto_id: r for foto_id, r in (lecturas or {}).items() if r is not None and r.error is None}
    # Confianza de cada línea de envío: la de la lectura de su propia foto (un albarán por línea)
    confianza_envios = {
        str(foto_id): {c: getattr(r, c).confianza for c in ("origen", "destino", "naturaleza", "peso_kg",
                                                            "numero_albaran", "hora_carga")}
        for foto_id, r in leidas.items()
    }
    respaldo_envios = {str(foto_id) for foto_id, r in leidas.items() if r.respaldo}
    # Coherencia con el histórico (propuesta B), en todas las líneas: leídas de una foto o escritas a mano y
    # guardadas. Marca, nunca corrige; una línea vacía no tiene nada que comparar
    conocidos = decas.valores_conocidos(conn, settings.destinos_sugeridos_path)
    limite = _limite_peso(conn, settings, v.matricula_tractora)
    revisiones = [coherencia.revisar_envio(e, conocidos, limite, settings.coherencia_umbral_similitud)
                  for e in v.envios]
    # Campos cuyo valor actual es el de la regla del vehículo: se pintan en azul ("regla")
    regla = {"cargador": False, "destino": False, "semirremolque": False}
    destinos_regla = [False] * len(v.envios)
    if modo == "editar":
        r = regla_vehiculo(conn, v.matricula_tractora)
        regla["cargador"] = r.cargador_id is not None and v.cargador_id == r.cargador_id
        # Un destino es de la regla si coincide con ella y la foto de su línea no leyó destino: el leído
        # nunca se marca, para que el cliente no lo vacíe ni lo sustituya al cambiar de tractora
        leidos = {foto_id for foto_id, lec in leidas.items() if lec.destino.valor}
        destinos_regla = [bool(r.destino) and str(e.get("destino", "")).strip() == r.destino
                          and id_o_none(str(e.get("foto_id", ""))) not in leidos for e in v.envios]
        regla["destino"] = any(destinos_regla)
        regla["semirremolque"] = bool(r.semirremolque) and v.matricula_semirremolque == r.semirremolque
    # Sugerencias para los <datalist> de origen y destino: solo sugieren, no precargan nada
    origenes, destinos = decas.sugerencias_lugares(conn, fichero_destinos=settings.destinos_sugeridos_path)
    return {
        "deca": deca,
        "v": v,
        "modo": modo,
        "errores": errores or [],
        "cargadores": cargadores,
        "tractoras": [x for x in vehiculos if x.tipo in ("tractora", "rigido")],
        "semirremolques": [x for x in vehiculos if x.tipo == "semirremolque"],
        "conductores": fichas.listar_usuarios(conn, rol="conductor") if usuario.rol == "oficina" else [],
        "confianza": confianza,
        "confianza_envios": confianza_envios,
        "respaldo_envios": respaldo_envios,
        "aviso_respaldo": captura.AVISO_RESPALDO,
        "revisiones": revisiones,
        "aviso_suma": coherencia.aviso_suma(v.envios, limite),
        "regla": regla,
        "destinos_regla": destinos_regla,
        "extraccion": extraccion,
        "hay_fotos": hay_fotos,
        "sin_clave": not settings.openrouter_api_key,
        "origenes": origenes,
        "destinos": destinos,
        "hoy": hoy_madrid(settings).isoformat(),
    }


def _pintar_form(
    request: Request, conn: sqlite3.Connection, settings: Settings, usuario: Usuario, deca: Deca,
    v: Valores, *, modo: str, errores: list[str] | None = None,
) -> Response:
    extraccion, hay_fotos, lecturas = (None, False, None)
    if modo == "editar":
        lecturas = captura.lecturas_por_foto(conn, deca.id)
        extraccion, hay_fotos = captura.fusion_de(lecturas), bool(lecturas)
    ctx = _contexto_form(conn, settings, usuario, deca, v, modo=modo, errores=errores,
                         extraccion=extraccion, hay_fotos=hay_fotos, lecturas=lecturas)
    plantilla = "decas/form.html"
    return render(request, plantilla, ctx, status_code=422 if errores else 200, usuario=usuario)


# ---------------------------------------------------------------- listado y alta


@router.get("/decas")
def listado(
    request: Request,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    q = request.query_params
    filtros: dict[str, Any] = {}
    aviso_fechas = False
    for campo in ("desde", "hasta"):
        valor = q.get(campo, "").strip()
        if valor:
            try:
                filtros[campo] = date.fromisoformat(valor)
            except ValueError:
                aviso_fechas = True
    if q.get("matricula", "").strip():
        filtros["matricula"] = q["matricula"].strip()
    if (cargador_id := id_o_none(q.get("cargador_id", ""))) is not None:
        filtros["cargador_id"] = cargador_id
    if q.get("estado") in ESTADOS:
        filtros["estado"] = q["estado"]
    limite = id_o_none(q.get("limite", ""))
    limite = LIMITE_LISTADO if limite is None else limite
    limite = max(1, min(limite, 1000))
    if usuario.rol == "conductor":
        filtros["conductor_id"] = usuario.id
    lista = decas.buscar(conn, **filtros, limite=limite + 1)
    hay_mas = len(lista) > limite
    cargadores = {c.id: c for c in fichas.listar_cargadores(conn, solo_activos=False)}
    params = {k: q.get(k, "") for k in ("desde", "hasta", "matricula", "cargador_id", "estado")}
    # Desplegable de matrículas: las activas y, para filtrar el histórico, las de baja que algún DeCA usó
    usadas = {r[0] for r in conn.execute(
        "SELECT matricula_tractora FROM decas UNION SELECT matricula_semirremolque FROM decas")}
    vehiculos = [v for v in fichas.listar_vehiculos(conn, solo_activos=False) if v.activo or v.matricula in usadas]
    matriculas = {t: sorted(v.matricula for v in vehiculos if v.tipo == t)
                  for t in ("tractora", "rigido", "semirremolque")}
    return render(
        request, "decas/lista.html",
        {"lista": lista[:limite], "hay_mas": hay_mas, "limite": limite, "cargadores": cargadores,
         "f": params, "aviso_fechas": aviso_fechas, "matriculas": matriculas},
        usuario=usuario,
    )


@router.get("/decas/avisos-peso")
def avisos_peso(
    request: Request,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Avisos de peso con el límite de otra tractora (app.js, al cambiarla en el formulario): la regla sigue
    siendo una sola, la de ``coherencia``. ``peso`` y ``magnitud`` van repetidos, uno por línea y en orden."""
    q = request.query_params
    envios = [{"peso_kg": p, "magnitud_alternativa": m}
              for p, m in zip(q.getlist("peso"), q.getlist("magnitud"), strict=False)]
    limite = _limite_peso(conn, settings, q.get("tractora"))
    return JSONResponse({"lineas": [coherencia.aviso_peso(e, limite) for e in envios],
                         "suma": coherencia.aviso_suma(envios, limite)},
                        headers={"Cache-Control": "no-store"})


@router.get("/decas/nuevo")
def nuevo(
    request: Request,
    usuario: Usuario = Depends(usuario_actual),
    settings: Settings = Depends(get_settings),
) -> Response:
    msg = request.query_params.get("msg")
    return render(request, "decas/nuevo.html", {"sin_clave": not settings.openrouter_api_key,
                                                "max_fotos": captura.MAX_ALBARANES,
                                                "reintento_qr": msg == "qr_ilegible"},
                  usuario=usuario)


@router.post("/decas/nuevo/manual")
def nuevo_manual(
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    activos = fichas.listar_cargadores(conn)
    if not activos:
        return redir("/decas/nuevo", "sin_cargadores")
    borrador = decas.crear_borrador(conn, captura.form_inicial(conn, settings, usuario, activos[0].id), usuario,
                                    settings=settings)
    return redir(f"/decas/{borrador.id}/editar")


def _separar_decas_ajenos(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, imagenes: list[bytes],
) -> tuple[list[int], list[bytes]]:
    """Un albarán cuyo QR descarga un DeCA ya emitido por el cargador se guarda como DeCA de
    tercero en vez de generar otro (``terceros.importar_desde_foto``, el mismo triaje que el bot). Devuelve
    los terceros guardados y las fotos que siguen como albarán (también las de un QR que no da un DeCA)."""
    terceros_ids: list[int] = []
    albaranes: list[bytes] = []
    for datos in imagenes:
        res = terceros.importar_desde_foto(conn, settings, usuario, datos)
        if res.tercero is not None:
            terceros_ids.append(res.tercero.tercero.id)
        else:
            albaranes.append(datos)
    return terceros_ids, albaranes


@router.post("/decas/nuevo/foto")
def nuevo_foto(
    background: BackgroundTasks,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
    datos: FormData = Depends(leer_form),
) -> Response:
    inicio = time.monotonic()
    plazo = plazo_lectura(settings)  # antes del QR: lo que tarde se descuenta del presupuesto de la lectura
    ficheros = [f for f in datos.getlist("fotos") if isinstance(f, UploadFile) and f.filename]
    if not 1 <= len(ficheros) <= captura.MAX_ALBARANES:
        return redir("/decas/nuevo", "sin_fotos")
    subidas = [f.file.read() for f in ficheros]
    captura.guardar_originales(settings, subidas)
    terceros_ids, albaranes = _separar_decas_ajenos(conn, settings, usuario, subidas)
    log.info("Foto web de %s: %d foto(s), %d KB subidos, triaje de terceros %d ms", usuario.usuario, len(subidas),
             sum(len(b) for b in subidas) // 1024, (time.monotonic() - inicio) * 1000)
    if terceros_ids:
        background.add_task(telegram.procesar_cola_en_segundo_plano, settings)  # la copia va a conductor y oficina
    if not albaranes:
        return redir(f"/terceros/{terceros_ids[0]}" if len(terceros_ids) == 1 else "/terceros")
    try:
        # «Seguir sin comprobar el QR»: la casilla que se ofrece tras un QR ilegible (albarán con un QR ajeno)
        res = captura.crear_borrador_desde_fotos(conn, settings, usuario, albaranes,
                                                 comprobar_qr=texto(datos, "sin_qr") != "1", plazo=plazo)
    except captura.SinCargadores:
        return redir("/decas/nuevo", "sin_cargadores")
    except captura.FotoInvalida:
        return redir("/decas/nuevo", "foto_invalida")
    except captura.QrIlegible as e:
        return redir("/decas/nuevo",
                     "qr_ilegible_deca_papel" if isinstance(e, captura.QrIlegibleDecaPapel) else "qr_ilegible")
    # Primero lo que pide una acción (repetir una foto, guardar el albarán en papel); lo informativo, después
    msg = ("foto_qr_ilegible" if res.qr_ilegibles else "deca_papel" if res.deca_papel
           else "terceros_guardados" if terceros_ids else None)
    return redir(f"/decas/{res.borrador.id}/editar", msg)


# ---------------------------------------------------------------- borrador: editar y generar


@router.get("/decas/{deca_id}/editar")
def editar_form(
    request: Request, deca_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    deca, envios, _ = _obtener_visible(conn, deca_id, usuario)
    if deca.estado != "borrador":
        return redir(f"/decas/{deca_id}", "no_editable")
    cargador_id: int | None = deca.cargador_id
    regla = regla_vehiculo(conn, deca.matricula_tractora)
    if not captura.editado_por_persona(conn, deca_id):
        if regla.cargador_id is not None:
            cargador_id = regla.cargador_id  # la regla del vehículo cuenta como elección
        else:
            extraccion = captura.extraccion_de_fotos(conn, deca_id)
            sugerido = None
            if extraccion is not None and extraccion.error is None:
                sugerido = sugerir_cargador(extraccion.cargador_texto.valor, fichas.listar_cargadores(conn))
            cargador_id = sugerido.id if sugerido else None
    v = _valores_desde_bd(deca, envios, cargador_id)
    v.ultima_foto = captura.ultima_foto(conn, deca_id)
    if regla.destino:
        for e in v.envios:
            if not e["destino"].strip():
                e["destino"] = regla.destino
    if regla.semirremolque and not v.matricula_semirremolque:
        v.matricula_semirremolque = regla.semirremolque
    return _pintar_form(request, conn, settings, usuario, deca, v, modo="editar")


def _guardar_borrador(
    request: Request, conn: sqlite3.Connection, settings: Settings, usuario: Usuario, deca: Deca,
    datos: FormData,
) -> Response | None:
    """Guarda el POST en el borrador; devuelve el formulario con errores, la vuelta al formulario si el bot
    añadió albaranes mientras se editaba (se conservan y hay que revisarlos: no se genera) o None."""
    v, form, errores = _leer_formulario(datos, usuario)
    if form is None:
        return _pintar_form(request, conn, settings, usuario, deca, v, modo="editar",
                            errores=_errores_previos(conn, deca, v, errores))
    try:
        nuevas = captura.guardar_formulario(conn, deca.id, form, usuario, v.ultima_foto)
    except decas.ValidacionError as e:
        return _pintar_form(request, conn, settings, usuario, deca, v, modo="editar", errores=e.errores)
    return redir(f"/decas/{deca.id}/editar", "albaranes_nuevos") if nuevas else None


@router.post("/decas/{deca_id}/editar")
def editar(
    request: Request, deca_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
    datos: FormData = Depends(leer_form),
) -> Response:
    deca, _, _ = _obtener_visible(conn, deca_id, usuario)
    if deca.estado != "borrador":
        return redir(f"/decas/{deca_id}", "no_editable")
    error = _guardar_borrador(request, conn, settings, usuario, deca, datos)
    return error or redir(f"/decas/{deca_id}/editar", "guardado")


@router.post("/decas/{deca_id}/generar")
def generar(
    request: Request, deca_id: int, background: BackgroundTasks,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
    datos: FormData = Depends(leer_form),
) -> Response:
    deca, _, _ = _obtener_visible(conn, deca_id, usuario)
    if deca.estado != "borrador":
        return redir(f"/decas/{deca_id}", "no_editable")
    if "fecha_transporte" in datos:
        # El botón «Generar» del formulario envía también los campos: se guardan primero
        error = _guardar_borrador(request, conn, settings, usuario, deca, datos)
        if error is not None:
            return error
    try:
        decas.generar(conn, settings, deca_id, usuario)
    except decas.ValidacionError as e:
        deca, envios, _ = decas.obtener(conn, deca_id)
        confirmado = captura.editado_por_persona(conn, deca_id)
        v = _valores_desde_bd(deca, envios, deca.cargador_id if confirmado else None)
        v.ultima_foto = captura.ultima_foto(conn, deca_id)
        errores = list(e.errores)
        if not confirmado:
            errores.insert(0, "Elige el cargador contractual de la lista")
        return _pintar_form(request, conn, settings, usuario, deca, v, modo="editar", errores=errores)
    # El aviso ya está en la cola (misma transacción); se envía tras responder y, si falla, lo reintenta el cron
    background.add_task(telegram.procesar_cola_en_segundo_plano, settings)
    return redir(f"/decas/{deca_id}", "generado")


# ---------------------------------------------------------------- detalle y transiciones


@router.get("/decas/{deca_id}")
def detalle(
    request: Request, deca_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    deca, envios, cargador = _obtener_visible(conn, deca_id, usuario)
    versiones = decas.versiones(conn, deca.numero) if deca.tiene_numero else [deca]
    if usuario.rol == "conductor" and deca.estado == "sustituido":
        # El conductor siempre ve la última versión de ese número (oficina, también la histórica)
        vigente = decas.ultima_emitida(versiones)
        if vigente is not None and vigente.id != deca.id and puede_ver(usuario, vigente):
            return redir(f"/decas/{vigente.id}")
    conductor = fichas.obtener_usuario(conn, deca.conductor_id) if deca.conductor_id else None
    # URL de las versiones sustituidas: app.js las borra de la caché del móvil (PDF, QR y página)
    retiradas = [] if deca.estado == "sustituido" else [
        u for x in versiones if x.estado == "sustituido"
        for u in (f"/d/{x.uuid_url}.pdf", f"/qr/{x.uuid_url}.png", f"/decas/{x.id}")
    ]
    lineas_auditoria = []
    if usuario.rol == "oficina":
        for x in versiones:
            lineas_auditoria += [dict(a) | {"version": x.version} for a in auditoria.listar(conn, x.id)]
        lineas_auditoria.sort(key=lambda a: a["id"])
    publica = deca.url_activa and publicacion.ruta_publica(settings, deca.uuid_url).is_file()
    return render(
        request, "decas/detalle.html",
        {
            "deca": deca, "envios": envios, "cargador": cargador, "conductor": conductor,
            "versiones": versiones, "auditoria": lineas_auditoria, "fotos": decas.fotos_de(conn, deca_id),
            "publica": publica, "url_publica": publicacion.url_publica(settings, deca.uuid_url),
            "movil": usuario.rol == "conductor", "retiradas": retiradas,
        },
        usuario=usuario,
    )


@router.get("/decas/{deca_id}/archivo.pdf")
def pdf_archivado(
    deca_id: int, usuario: Usuario = Depends(requiere_oficina),
    conn: sqlite3.Connection = Depends(get_conn), settings: Settings = Depends(get_settings),
) -> Response:
    """PDF archivado para oficina durante la conservación, también cuando la URL pública ya caducó."""
    deca = decas.obtener(conn, deca_id)[0]
    ruta = decas.pdf_archivado(settings, deca)
    return FileResponse(ruta, media_type="application/pdf", headers={
        "Cache-Control": "private, no-store",
        "Content-Disposition": f'inline; filename="deca-{deca.numero}-v{deca.version}.pdf"'})


@router.post("/decas/{deca_id}/en-ruta")
def en_ruta(
    deca_id: int, usuario: Usuario = Depends(usuario_actual), conn: sqlite3.Connection = Depends(get_conn)
) -> Response:
    """Conductor u oficina. «Entregado» no tiene ruta: lo pone la tarea diaria (``decas.entregar_vencidos``)."""
    _obtener_visible(conn, deca_id, usuario)
    try:
        decas.marcar_en_ruta(conn, deca_id, usuario)
    except decas.TransicionInvalida:
        return redir(f"/decas/{deca_id}", "transicion")
    return redir(f"/decas/{deca_id}", "en_ruta")


@router.post("/decas/{deca_id}/anular")
def anular(
    deca_id: int, background: BackgroundTasks,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
    datos: FormData = Depends(leer_form),
) -> Response:
    if usuario.rol != "oficina":
        raise Prohibido()
    decas.obtener(conn, deca_id)
    motivo = texto(datos, "motivo")
    try:
        decas.anular(conn, settings, deca_id, motivo, usuario)
    except decas.ValidacionError:
        return redir(f"/decas/{deca_id}", "motivo")
    except decas.TransicionInvalida:
        return redir(f"/decas/{deca_id}", "transicion")
    background.add_task(telegram.procesar_cola_en_segundo_plano, settings)
    return redir(f"/decas/{deca_id}", "anulado")


# ---------------------------------------------------------------- modificar (versión nueva)


@router.get("/decas/{deca_id}/modificar")
def modificar_form(
    request: Request, deca_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    deca, envios, _ = _obtener_visible(conn, deca_id, usuario)
    if deca.estado not in ("generado", "en_ruta"):
        return redir(f"/decas/{deca_id}", "no_modificable")
    return _pintar_form(request, conn, settings, usuario, deca,
                        _valores_desde_bd(deca, envios, deca.cargador_id), modo="modificar")


@router.post("/decas/{deca_id}/modificar")
def modificar(
    request: Request, deca_id: int, background: BackgroundTasks,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
    datos: FormData = Depends(leer_form),
) -> Response:
    deca, _, _ = _obtener_visible(conn, deca_id, usuario)
    if deca.estado not in ("generado", "en_ruta"):
        return redir(f"/decas/{deca_id}", "no_modificable")
    v, form, errores = _leer_formulario(datos, usuario)
    if not v.motivo:
        errores.insert(0, "El motivo de la modificación es obligatorio")
    if form is None or errores:
        if form is None:
            errores = _errores_previos(conn, deca, v, errores)
        return _pintar_form(request, conn, settings, usuario, deca, v, modo="modificar", errores=errores)
    try:
        nuevo = decas.modificar(conn, settings, deca_id, form, v.motivo, usuario)
    except decas.ValidacionError as e:
        return _pintar_form(request, conn, settings, usuario, deca, v, modo="modificar", errores=e.errores)
    background.add_task(telegram.procesar_cola_en_segundo_plano, settings)
    return redir(f"/decas/{nuevo.id}", "modificado")


# ---------------------------------------------------------------- foto original


@router.get("/decas/{deca_id}/foto/{foto_id}")
def foto(
    deca_id: int, foto_id: int,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    _obtener_visible(conn, deca_id, usuario)
    ruta = settings.data_dir / decas.ruta_foto(conn, deca_id, foto_id)  # relativa a DATA_DIR
    if not ruta.is_file():
        raise decas.NoEncontrado(f"fichero de la foto {foto_id}")
    return FileResponse(ruta, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

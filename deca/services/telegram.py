"""Bot de Telegram: cliente mínimo de la Bot API, avisos de DeCA y comandos del chat.

Sin FastAPI: la capa web solo recibe el webhook y encola estas funciones. Todo es best-effort:
los fallos de red o las respuestas ``ok: false`` se registran en el log ``deca.telegram`` (warning)
y, en los avisos de un DeCA, en la auditoría (``telegram_error``); nunca se propagan ni deshacen
nada del DeCA. Sin ``TELEGRAM_BOT_TOKEN`` o sin ``TELEGRAM_WEBHOOK_SECRET`` no se hace ninguna
llamada de red.

El token va en la URL de la Bot API (``/bot<token>/<metodo>``): jamás se escribe en el log. Además
de redactarlo en nuestros mensajes, se instala un filtro sobre el logger de ``httpx`` (que a nivel
INFO escribe la URL de cada petición).
"""

from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timedelta
from typing import Any, Literal, cast

import httpx

from deca import db
from deca.config import Settings
from deca.extraccion import qr_lector
from deca.limite import VentanaIntentos
from deca.models import Deca, DecaTercero, Envio, Usuario
from deca.services import auditoria, captura, decas, fichas, notificaciones, publicacion, qr, terceros
from deca.services.pdf import fmt_peso
from deca.tiempo import ahora_utc, fecha_leida, hoy_en

log = logging.getLogger("deca.telegram")

Evento = Literal["generado", "modificado", "anulado"]

LIMITE_CAPTION = 1024  # Telegram corta el pie de un documento o foto en 1024 caracteres
LIMITE_MENSAJE = 4096
MAX_DECAS_HOY = 30
MAX_BYTES_IMAGEN = 20 * 1024 * 1024  # límite de descarga de la Bot API (getFile)
TIPOS_IMAGEN = ("image/jpeg", "image/png")

_URL_BOT = re.compile(r"/bot[^/\s]+/")

_ETIQUETA_EVENTO: dict[str, str] = {
    "generado": "Generado",
    "modificado": "Modificado (nueva versión)",
    "anulado": "ANULADO",
}

AYUDA = (
    "Comandos:\n"
    "/start CODIGO — vincula este chat con tu usuario de DeCA\n"
    "/hoy — tus DeCA de hoy\n"
    "/pin — PIN nuevo para entrar en la app (cierra tus sesiones abiertas)\n\n"
    "Envíame la foto del albarán y te devuelvo el borrador para revisarlo. Si el viaje lleva varios "
    f"albaranes (hasta {captura.MAX_ALBARANES}), mándalos juntos en un álbum: "
    "cada uno será un movimiento del mismo DeCA.\n"
    "Si el albarán lleva el QR del DeCA del cargador, guardo su copia y no hace falta otro."
)
INSTRUCCIONES = (
    "Para recibir tus DeCA aquí, pide tu código en la ficha de usuario (o en «Vincular Telegram» "
    "dentro de la app) y envía /start CODIGO"
)
FOTO_SIN_VINCULAR = "Para crear un borrador con la foto del albarán, primero vincula este chat.\n\n" + INSTRUCCIONES
FOTO_NO_IMAGEN = ("Solo puedo leer la foto del albarán en JPEG o PNG. Envíala como foto o como archivo "
                  ".jpg o .png.")
FOTO_GRANDE = "La imagen pasa de 20 MB. Envíala como foto (Telegram la reduce) o como un archivo más pequeño."
FOTO_SIN_DESCARGA = "No he podido descargar la foto de Telegram. Vuelve a enviarla en un momento."
FOTO_ILEGIBLE = "No he podido abrir la imagen (usa JPEG o PNG). Vuelve a enviarla."
FOTO_SIN_CARGADORES = ("No hay cargadores activos en la app: pide a oficina que dé de alta uno y vuelve a "
                       "enviar la foto.")
FOTO_MAXIMO = (f"Este borrador ya tiene {captura.MAX_ALBARANES} albaranes, el máximo por DeCA: la foto no se ha "
               "añadido. Si hay más movimientos, añádelos a mano en la app.")
FOTO_REPETIDA = "Esta foto ya está en el borrador: no la añado otra vez."
FOTO_QR_ILEGIBLE = ("No se lee el QR «DeCA» (el que lleva ese rótulo): repite la foto más cerca. "
                    "Si ese QR no es un DeCA, reenvíala con el texto «sin qr».")
FOTO_ERROR = "No he podido crear el borrador por un error interno. Créalo desde la app con la foto."
TERCERO_ERROR = "No he podido guardar el DeCA por un error interno. Avisa a oficina."
PDF_SIN_VINCULAR = "Para guardar un DeCA, primero vincula este chat.\n\n" + INSTRUCCIONES
_URL_EN_TEXTO = re.compile(r"https?://\S+", re.IGNORECASE)



class _FiltroToken(logging.Filter):
    """Redacta ``/bot<token>/`` en cualquier mensaje del logger donde se instale."""

    def filter(self, record: logging.LogRecord) -> bool:
        mensaje = record.getMessage()
        if "/bot" in mensaje:
            record.msg = _URL_BOT.sub("/bot***/", mensaje)
            record.args = None
        return True


for _nombre in ("httpx", "httpcore"):
    logging.getLogger(_nombre).addFilter(_FiltroToken())


def _redactar(texto: str, settings: Settings) -> str:
    """Quita el token (y la forma ``/bot…/``) de un texto antes de loguearlo o auditarlo."""
    texto = _URL_BOT.sub("/bot***/", texto)
    if settings.telegram_bot_token:
        texto = texto.replace(settings.telegram_bot_token, "***")
    return texto


# ---------------------------------------------------------------- cliente de la Bot API


def _peticion(
    settings: Settings,
    metodo: str,
    *,
    data: dict[str, Any] | None = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
) -> tuple[Any, str | None]:
    """POST a ``{api_base}/bot{token}/{metodo}``. Devuelve ``(result, None)`` o ``(None, error)``."""
    if not settings.telegram_activo:
        return None, "Telegram desactivado"
    url = f"{settings.telegram_api_base.rstrip('/')}/bot{settings.telegram_bot_token}/{metodo}"
    try:
        with httpx.Client(timeout=settings.telegram_timeout_s) as client:
            resp = client.post(url, data=data, files=files)
        cuerpo = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        error = _redactar(f"{type(e).__name__}: {e}", settings)
        log.warning("Telegram %s falló: %s", metodo, error)
        return None, error
    if not isinstance(cuerpo, dict) or not cuerpo.get("ok"):
        descripcion = cuerpo.get("description") if isinstance(cuerpo, dict) else None
        error = _redactar(f"HTTP {resp.status_code}: {descripcion or 'respuesta no válida'}", settings)
        log.warning("Telegram %s respondió error: %s", metodo, error)
        return None, error
    return cuerpo.get("result"), None


def _mensaje(settings: Settings, chat_id: str | int, texto: str, parse_mode: str = "HTML") -> str | None:
    """Envía un mensaje; devuelve el error (o None si fue bien)."""
    datos = {"chat_id": str(chat_id), "text": texto[:LIMITE_MENSAJE], "disable_web_page_preview": "true"}
    if parse_mode:
        datos["parse_mode"] = parse_mode
    return _peticion(settings, "sendMessage", data=datos)[1]


def enviar_mensaje(settings: Settings, chat_id: str | int, texto: str, parse_mode: str = "HTML") -> bool:
    return _mensaje(settings, chat_id, texto, parse_mode) is None


def _enviar_archivo(
    settings: Settings, chat_id: str | int, metodo: str, campo: str, archivo: tuple[str, bytes, str], caption: str
) -> str | None:
    """``sendDocument``/``sendPhoto`` con pie HTML; devuelve el error (o None si fue bien)."""
    _, error = _peticion(
        settings, metodo,
        data={"chat_id": str(chat_id), "caption": recortar_caption(caption), "parse_mode": "HTML"},
        files={campo: archivo},
    )
    return error


def set_webhook(settings: Settings, url: str, secret: str) -> bool:
    """Registra el webhook; ``secret_token`` hace que Telegram mande la cabecera
    ``X-Telegram-Bot-Api-Secret-Token`` en cada update."""
    datos = {"url": url, "secret_token": secret, "allowed_updates": '["message"]'}
    return _peticion(settings, "setWebhook", data=datos)[1] is None


def get_webhook_info(settings: Settings) -> dict[str, Any]:
    resultado, _ = _peticion(settings, "getWebhookInfo")
    return resultado if isinstance(resultado, dict) else {}


def descargar_archivo(settings: Settings, file_id: str) -> tuple[bytes | None, str | None]:
    """``getFile`` + descarga de ``{api_base}/file/bot{token}/{file_path}``. Devuelve ``(bytes, None)``
    o ``(None, error)`` con el token redactado; nunca lanza."""
    resultado, error = _peticion(settings, "getFile", data={"file_id": file_id})
    if error is not None:
        return None, error
    ruta = resultado.get("file_path") if isinstance(resultado, dict) else None
    if not isinstance(ruta, str) or not ruta:
        log.warning("Telegram getFile sin file_path")
        return None, "getFile sin file_path"
    tamano = resultado.get("file_size")
    if isinstance(tamano, int) and tamano > MAX_BYTES_IMAGEN:
        return None, f"archivo de {tamano} bytes (máximo {MAX_BYTES_IMAGEN})"
    url = f"{settings.telegram_api_base.rstrip('/')}/file/bot{settings.telegram_bot_token}/{ruta}"
    try:
        with httpx.Client(timeout=settings.telegram_timeout_s) as client:
            resp = client.get(url)
        resp.raise_for_status()
    except httpx.HTTPError as e:
        error = _redactar(f"{type(e).__name__}: {e}", settings)
        log.warning("Descarga de archivo de Telegram falló: %s", error)
        return None, error
    if len(resp.content) > MAX_BYTES_IMAGEN:
        return None, f"archivo de {len(resp.content)} bytes (máximo {MAX_BYTES_IMAGEN})"
    return resp.content, None


def recortar_caption(texto: str, limite: int = LIMITE_CAPTION) -> str:
    """Recorta a ``limite`` caracteres con elipsis sin dejar una entidad o etiqueta HTML a medias."""
    if len(texto) <= limite:
        return texto
    corte = texto[: limite - 1 - 20]  # sitio para cerrar las etiquetas que el corte deje abiertas
    corte = re.sub(r"&[#A-Za-z0-9]*$", "", corte)
    corte = re.sub(r"<[^>]*$", "", corte)
    # Una etiqueta abierta (p. ej. el <a> final del pie) hace que Telegram rechace el mensaje entero
    abiertas: list[str] = []
    for m in re.finditer(r"<(/?)([a-z]+)[^>]*>", corte):
        if not m.group(1):
            abiertas.append(m.group(2))
        elif abiertas and abiertas[-1] == m.group(2):
            abiertas.pop()
    return corte.rstrip() + "…" + "".join(f"</{t}>" for t in reversed(abiertas))


# ---------------------------------------------------------------- avisos de DeCA


def _peso(valor: float | None, alternativa: str | None) -> str:
    if valor is not None:
        return f"{fmt_peso(valor)} kg"  # igual que en el PDF (1.234,5 kg; antes salía «1.234» y 0,4 → «0»)
    return alternativa or ""


def _linea_envio(env: Envio) -> str:
    """Un movimiento en una línea (aviso del DeCA y resumen del borrador); «—» en lo que falte."""
    e = html.escape
    albaran = f" · albarán {e(env.numero_albaran)}" if env.numero_albaran else ""
    return (f"{env.orden}. {e(env.origen) or '—'} → {e(env.destino) or '—'} · {e(env.naturaleza) or '—'} · "
            f"{e(_peso(env.peso_kg, env.magnitud_alternativa)) or '—'}{albaran}")


def texto_deca(conn: sqlite3.Connection, settings: Settings, deca: Deca, evento: Evento,
               motivo: str | None = None) -> str:
    """Texto HTML (escapado) del aviso de un DeCA propio. Nueva versión y anulación empiezan avisando
    de que el documento anterior ya no vale."""
    _, envios, cargador = decas.obtener(conn, deca.id)
    e = html.escape
    lineas: list[str] = []
    if evento == "modificado":
        lineas.append(f"<b>SUSTITUYE a {e(deca.numero)} v{deca.version - 1}</b> — motivo: {e(motivo or '')}")
    elif evento == "anulado":
        lineas.append(f"<b>ANULADO</b> — motivo: {e(motivo or '')}")
    lineas += [
        f"<b>DeCA {e(deca.numero)} v{deca.version}</b> · {_ETIQUETA_EVENTO[evento]}",
        f"Fecha de transporte: {deca.fecha_transporte.strftime('%d/%m/%Y')}",
        f"Cargador: {e(cargador.razon_social)}",
    ]
    lineas += [_linea_envio(env) for env in envios]
    vehiculos = f"Tractora: {e(deca.matricula_tractora)}"
    if deca.matricula_semirremolque:
        vehiculos += f" · Semirremolque: {e(deca.matricula_semirremolque)}"
    lineas.append(vehiculos)
    if evento == "anulado":
        lineas.append("La URL pública de este DeCA está retirada.")
    else:
        lineas.append(e(publicacion.url_publica(settings, deca.uuid_url)))
    return "\n".join(lineas)


def _enviar_pdf_y_qr(
    settings: Settings, chat: str, ruta_pdf: str | None, nombre: str, texto: str, falta: str,
    qr_url: str | None, pie_qr: str,
) -> str | None:
    """El PDF con ``texto`` de pie (solo el texto si no hay PDF; ``falta`` va al log) y, si fue bien y
    hay ``qr_url``, la foto de su QR. Devuelve el error del primer envío (o None)."""
    pdf: bytes | None = None
    if ruta_pdf:
        try:
            pdf = (settings.data_dir / ruta_pdf).read_bytes()
        except OSError:
            log.warning(falta)
    if pdf is not None:
        error = _enviar_archivo(settings, chat, "sendDocument", "document", (nombre, pdf, "application/pdf"), texto)
    else:
        error = _mensaje(settings, chat, texto)
    if error is None and qr_url:
        _enviar_archivo(settings, chat, "sendPhoto", "photo", ("qr.png", qr.qr_png(qr_url), "image/png"), pie_qr)
    return error


def _enviar_deca(conn: sqlite3.Connection, settings: Settings, chat: str, deca_id: int, tipo: str,
                 datos: dict[str, Any]) -> str | None:
    deca, _, _ = decas.obtener(conn, deca_id)
    evento = cast(Evento, tipo)  # solo generado/modificado/anulado llevan deca_id
    return _enviar_pdf_y_qr(
        settings, chat, deca.ruta_pdf, f"deca-{deca.numero}-v{deca.version}.pdf",
        texto_deca(conn, settings, deca, evento, datos.get("motivo")),
        f"No se encontró el PDF de archivo de {deca.numero} v{deca.version}",
        None if evento == "anulado" else publicacion.url_publica(settings, deca.uuid_url),
        f"QR de DeCA {html.escape(deca.numero)} v{deca.version}",
    )


_TITULO_TERCERO: dict[str, str] = {
    "importado": "DeCA de tercero importado",
    "asignado": "DeCA de tercero asignado",
    "validacion_error": "URGENTE: DeCA de tercero con errores",
}


def _enviar_tercero_a(settings: Settings, chat: str, t: DecaTercero, titulo: str) -> str | None:
    """Copia en PDF + QR original (regenerado con la URL del tercero: es la que debe descargar la
    inspección, no una nuestra)."""
    return _enviar_pdf_y_qr(
        settings, chat, t.ruta_pdf, f"deca-tercero-{t.id}.pdf", texto_tercero(settings, t, titulo),
        f"No se encontró la copia del DeCA de tercero {t.id}",
        t.url_origen, "QR original del DeCA: enséñalo en inspección",
    )


def _texto_importacion_fallida(datos: dict[str, Any]) -> str:
    e = html.escape
    return (f"<b>URGENTE: no se pudo importar un DeCA de tercero</b>\n"
            f"Quién: {e(str(datos.get('usuario', '')))}\nMotivo: {e(str(datos.get('motivo', '')))}\n"
            f"URL: {e(str(datos.get('url', '')))}\nLlamad al consignatario antes de que salga el camión.")


def _enviar_fila(conn: sqlite3.Connection, settings: Settings, fila: sqlite3.Row) -> str | None:
    datos = json.loads(fila["datos_json"] or "{}")
    if fila["deca_id"] is not None:
        return _enviar_deca(conn, settings, fila["chat_id"], fila["deca_id"], fila["tipo"], datos)
    if fila["tercero_id"] is not None:
        t = terceros.obtener(conn, fila["tercero_id"])
        return _enviar_tercero_a(settings, fila["chat_id"], t, _TITULO_TERCERO[fila["tipo"]])
    return _mensaje(settings, fila["chat_id"], _texto_importacion_fallida(datos))


_RETRY_AFTER = re.compile(r"retry after (\d+)", re.IGNORECASE)


def procesar_cola(conn: sqlite3.Connection, settings: Settings, ahora: datetime | None = None) -> dict[str, int]:
    """Envía los avisos vencidos de la cola. Un fallo suma un intento (espera 1, 2, 4, 8 min); al 5.º
    queda en ``error``. Un 429 no gasta intento: aplaza el resto del lote hasta su ``retry_after`` y para.
    Nunca lanza por Telegram."""
    resultado = {"enviadas": 0, "reintentar": 0, "agotadas": 0}
    if not settings.telegram_activo:
        return resultado
    ahora = ahora or ahora_utc()
    lote = notificaciones.reservar(conn, ahora,
                                   espera_oficina=timedelta(minutes=settings.telegram_oficina_espera_min))
    for n, fila in enumerate(lote):
        try:
            error = _enviar_fila(conn, settings, fila)
        except Exception as exc:  # p. ej. el DeCA ya no existe: se reintenta y acaba en error, visible
            log.exception("Fallo preparando el aviso %s", fila["id"])
            error = f"{type(exc).__name__}: {exc}"
        auditar = fila["deca_id"] is not None
        if error is None:
            notificaciones.marcar_enviada(conn, fila["id"], ahora)
            resultado["enviadas"] += 1
            if auditar:
                auditoria.registrar(conn, deca_id=fila["deca_id"], accion="telegram_enviado", usuario=None,
                                    antes=None, despues={"evento": fila["tipo"], "chat_id": fila["chat_id"]})
            continue
        m = _RETRY_AFTER.search(error)
        if m:
            # 429: Telegram pide esperar. No gasta intento y no se martillea con el resto del lote.
            notificaciones.aplazar(conn, [f["id"] for f in lote[n:]], ahora + timedelta(seconds=int(m.group(1))),
                                   error)
            resultado["reintentar"] += len(lote) - n
            break
        estado = notificaciones.marcar_fallida(conn, fila, error, ahora)
        resultado["agotadas" if estado == "error" else "reintentar"] += 1
        if auditar:
            auditoria.registrar(conn, deca_id=fila["deca_id"], accion="telegram_error", usuario=None, antes=None,
                                despues={"evento": fila["tipo"], "usuario_id": fila["usuario_id"],
                                         "chat_id": fila["chat_id"], "error": error, "estado": estado})
    if any(resultado.values()):
        log.info("Cola de Telegram: %s", resultado)
    return resultado


def procesar_cola_en_segundo_plano(settings: Settings) -> None:
    """Para ``BackgroundTasks`` tras generar/modificar/anular/importar: conexión propia y ningún error
    hacia arriba (el cron de cada minuto recoge lo que quede)."""
    if not settings.telegram_activo:
        return
    try:
        conn = db.connect(settings)
        try:
            procesar_cola(conn, settings)
        finally:
            conn.close()
    except Exception:
        log.exception("Fallo inesperado procesando la cola de Telegram")


# ---------------------------------------------------------------- comandos del chat


def decas_de_hoy(conn: sqlite3.Connection, settings: Settings, usuario: Usuario | None) -> list[Deca]:
    """Conductor: sus DeCA de hoy y los que siguen en ruta de días anteriores; oficina (o el grupo de
    oficina, ``None``): todos los de hoy. Solo documentos emitidos (ni borradores ni sustituidos)."""
    hoy = hoy_en(settings.zona_horaria)
    conductor_id = usuario.id if usuario is not None and usuario.rol == "conductor" else None
    lista = decas.buscar(conn, desde=hoy, hasta=hoy, conductor_id=conductor_id)
    if usuario is not None and usuario.rol == "conductor":
        lista += decas.buscar(conn, hasta=hoy - timedelta(days=1), estado="en_ruta", conductor_id=usuario.id)
    # Cronológico: el más reciente al final del mensaje (pedido por oficina, 2026-11-23).
    return sorted((d for d in lista if d.estado not in ("borrador", "sustituido")),
                  key=lambda d: (d.fecha_transporte, d.id))


def texto_hoy(conn: sqlite3.Connection, settings: Settings, usuario: Usuario | None) -> str:
    lista = decas_de_hoy(conn, settings, usuario)
    ajenos = terceros.de_hoy(conn, settings, usuario)[::-1]  # de_hoy viene del más nuevo al más viejo
    hoy = hoy_en(settings.zona_horaria).strftime("%d/%m/%Y")
    if not lista and not ajenos:
        return f"No hay DeCA para hoy ({hoy})."
    e = html.escape
    bloques = [f"<b>DeCA de hoy ({hoy})</b>"]
    if len(lista) > MAX_DECAS_HOY:
        bloques.append(f"… {len(lista) - MAX_DECAS_HOY} anteriores no se muestran (míralos en la app).")
    for d in lista[-MAX_DECAS_HOY:]:
        _, envios, _ = decas.obtener(conn, d.id)
        ruta = f"{e(envios[0].origen)} → {e(envios[0].destino)}" if envios else ""
        bloque = [f"<b>{e(d.numero)} v{d.version}</b> · {e(d.estado.replace('_', ' '))} · "
                  f"{e(d.matricula_tractora)}"]
        if ruta:
            bloque.append(ruta)
        if d.url_activa and publicacion.ruta_publica(settings, d.uuid_url).is_file():
            bloque.append(e(publicacion.url_publica(settings, d.uuid_url)))
        bloques.append("\n".join(bloque))
    if ajenos:
        bloques.append("<b>DeCA de terceros</b>")
        for t in ajenos[-MAX_DECAS_HOY:]:
            bloque = [f"<b>Emitido por {e(t.cargador or 'emisor sin leer')}</b> · "
                      f"{_VALIDACION[t.validacion_estado]}"
                      + (f" · {e(t.matricula_tractora)}" if t.matricula_tractora else "")]
            if t.envios:
                bloque.append(f"{e(t.envios[0].origen or '?')} → {e(t.envios[0].destino or '?')}")
            if t.url_origen:
                bloque.append(e(t.url_origen))
            bloque.append(e(_url_tercero(settings, t)))
            bloques.append("\n".join(bloque))
    return "\n\n".join(bloques)


# ---------------------------------------------------------------- DeCA de terceros

_VALIDACION: dict[str, str] = {"ok": "validación correcta", "aviso": "con avisos", "error": "CON ERRORES"}


def _url_tercero(settings: Settings, t: DecaTercero) -> str:
    return f"{settings.base_url.rstrip('/')}/terceros/{t.id}"


def texto_tercero(settings: Settings, t: DecaTercero, titulo: str) -> str:
    """Pie HTML (escapado) de un DeCA de tercero: emisor, datos leídos, validación y URL original."""
    e = html.escape
    lineas = [f"<b>{e(titulo)}</b>", f"Emitido por {e(t.cargador or 'emisor sin leer')}"
              + (f" ({e(t.cargador_nif)})" if t.cargador_nif else "")]
    if t.fecha_transporte:
        lineas.append(f"Fecha de transporte: {t.fecha_transporte.strftime('%d/%m/%Y')}")
    for i, env in enumerate(t.envios, 1):
        lineas.append(f"{i}. {e(env.origen or '?')} → {e(env.destino or '?')} · {e(env.naturaleza or '')}"
                      f" · {e(env.peso_o_magnitud or '')}")
    matriculas = " · ".join(m for m in (t.matricula_tractora, t.matricula_semirremolque) if m)
    if matriculas:
        lineas.append(f"Matrículas: {e(matriculas)}")
    lineas.append(f"Validación: {_VALIDACION[t.validacion_estado]}")
    for aviso in t.avisos[:6]:
        lineas.append(f"· {e(aviso)}")
    if t.url_origen:
        lineas.append(e(t.url_origen))
    lineas.append(f'<a href="{e(_url_tercero(settings, t))}">Ver en la app</a>')
    return "\n".join(lineas)


def _responder_importacion(conn: sqlite3.Connection, settings: Settings, chat_id: str,
                           res: terceros.ResultadoImportacion) -> None:
    """Nuevo: la cola lleva el PDF y el QR a conductor y oficina (se procesa ya). Repetido: se le
    reenvía solo a quien lo manda, que así recupera el QR."""
    if res.nuevo:
        procesar_cola(conn, settings)
        if not conn.execute("SELECT 1 FROM notificaciones WHERE tercero_id = ? AND chat_id = ?",
                            (res.tercero.id, chat_id)).fetchone():
            _enviar_tercero_a(settings, chat_id, res.tercero, "DeCA de tercero importado")
    elif res.cambiado:
        procesar_cola(conn, settings)  # el aviso urgente de «ha cambiado en origen»
        _enviar_tercero_a(settings, chat_id, res.tercero,
                          "OJO: este DeCA ha cambiado en origen; la copia guardada está desfasada")
    else:
        _enviar_tercero_a(settings, chat_id, res.tercero, "Ya importado")


def _tercero_desde_url(conn: sqlite3.Connection, settings: Settings, chat_id: str, usuario: Usuario,
                       url: str) -> None:
    """Importa el DeCA del enlace pegado en el chat; si no descarga un PDF se avisa a oficina y al conductor."""
    try:
        res = terceros.importar_desde_url(conn, settings, usuario, url)
    except terceros.DescargaFallida as e:
        procesar_cola(conn, settings)
        enviar_mensaje(settings, chat_id, html.escape(f"Hay un problema con este DeCA: {e} Llama a la "
                                                      "oficina antes de salir (ya está avisada)."))
        return
    except Exception:
        log.warning("Fallo importando el DeCA de tercero de %s", usuario.usuario, exc_info=True)
        enviar_mensaje(settings, chat_id, TERCERO_ERROR)
        return
    _responder_importacion(conn, settings, chat_id, res)


def _procesar_pdf(conn: sqlite3.Connection, settings: Settings, chat_id: str, documento: dict[str, Any]) -> None:
    """PDF enviado como archivo: DeCA de tercero; la URL original sale del QR de sus imágenes."""
    usuario = fichas.usuario_por_chat_telegram(conn, chat_id)
    if usuario is None:
        enviar_mensaje(settings, chat_id, PDF_SIN_VINCULAR)
        return
    tamano = documento.get("file_size")
    if isinstance(tamano, int) and tamano > terceros.MAX_BYTES_PDF:
        enviar_mensaje(settings, chat_id, "El PDF pasa de 6 MB: no parece un DeCA.")
        return
    datos, error = descargar_archivo(settings, str(documento["file_id"]))
    if datos is None or not datos.startswith(b"%PDF"):
        log.warning("PDF de %s sin descargar o no válido: %s", usuario.usuario, error)
        enviar_mensaje(settings, chat_id, "No he podido abrir ese PDF. Vuelve a enviarlo.")
        return
    # Solo un QR https puede ser la URL de un DeCA (Resolución 3º.1): es el que se enseñará en inspección
    url = next((u for u in qr_lector.urls_en_pdf(datos) if u.lower().startswith("https://")), None)
    try:
        res = terceros.importar_pdf(conn, settings, usuario, datos, url)
    except Exception:
        log.warning("Fallo importando el PDF de tercero de %s", usuario.usuario, exc_info=True)
        enviar_mensaje(settings, chat_id, TERCERO_ERROR)
        return
    _responder_importacion(conn, settings, chat_id, res)


# ---------------------------------------------------------------- límite de /start fallidos

# El código de vinculación tiene 6 caracteres (~30 bits) y vincular da acceso a /pin: sin límite se podría
# probar por fuerza bruta. Se cuentan los /start con código erróneo por chat y en total, en una ventana
# deslizante; basta en memoria porque hay un solo proceso de uvicorn (como los candados de álbum).
MAX_START_FALLIDOS_CHAT = 5
MAX_START_FALLIDOS_TOTAL = 50
VENTANA_START_S = 3600.0
DEMASIADOS_INTENTOS = "Demasiados intentos de vinculación. Espera una hora o pide el código a oficina."
_start_por_chat = VentanaIntentos(MAX_START_FALLIDOS_CHAT, VENTANA_START_S)
_start_total = VentanaIntentos(MAX_START_FALLIDOS_TOTAL, VENTANA_START_S)  # una sola clave: todos los chats


def reiniciar_limite_start() -> None:
    _start_por_chat.reiniciar()
    _start_total.reiniciar()


def _start_bloqueado(chat_id: str) -> bool:
    ahora = time.monotonic()
    return _start_por_chat.bloqueado(chat_id, ahora) | _start_total.bloqueado("", ahora)


def _anotar_start_fallido(chat_id: str) -> None:
    ahora = time.monotonic()
    _start_por_chat.anotar(chat_id, ahora)
    _start_total.anotar("", ahora)


# ---------------------------------------------------------------- foto del albarán → borrador

# Las fotos de un álbum llegan en updates casi simultáneos que se procesan en hilos distintos; sin
# serializarlos, cada una crearía su propio borrador. Un candado por álbum (repartido por hash en un
# conjunto fijo para no acumular memoria) basta con el único proceso de uvicorn de producción.
_CANDADOS_ALBUM = [threading.Lock() for _ in range(16)]


def _candado_album(media_group: str | None) -> threading.Lock | None:
    return _CANDADOS_ALBUM[hash(media_group) % len(_CANDADOS_ALBUM)] if media_group else None


def _imagen_del_mensaje(mensaje: dict[str, Any]) -> tuple[str | None, str | None]:
    """``(file_id, None)`` si el mensaje trae una imagen utilizable, ``(None, texto_para_el_chat)``
    si trae una que no vale y ``(None, None)`` si no trae ninguna."""
    fotos = mensaje.get("photo")
    if isinstance(fotos, list) and fotos:
        mayor = fotos[-1]  # Telegram ordena los tamaños de menor a mayor
        if isinstance(mayor, dict) and isinstance(mayor.get("file_id"), str):
            tamano = mayor.get("file_size")
            if isinstance(tamano, int) and tamano > MAX_BYTES_IMAGEN:
                return None, FOTO_GRANDE
            return mayor["file_id"], None
        return None, FOTO_NO_IMAGEN
    documento = mensaje.get("document")
    if isinstance(documento, dict):
        if documento.get("mime_type") not in TIPOS_IMAGEN or not isinstance(documento.get("file_id"), str):
            return None, FOTO_NO_IMAGEN
        tamano = documento.get("file_size")
        if isinstance(tamano, int) and tamano > MAX_BYTES_IMAGEN:
            return None, FOTO_GRANDE
        return documento["file_id"], None
    return None, None


def _fmt_fecha(valor: str | None) -> str | None:
    fecha = fecha_leida(valor)
    return fecha.strftime("%d/%m/%Y") if fecha else None


def texto_captura(conn: sqlite3.Connection, settings: Settings, res: captura.ResultadoCaptura,
                  titulo: str) -> str:
    """Respuesta HTML (escapada) a una foto: lo leído con su confianza, resumen de los movimientos del
    borrador si ya hay más de uno (álbum), avisos y enlace al borrador."""
    e = html.escape
    r = res.resultado
    lineas = [f"<b>{e(titulo)}</b>"]
    leido = r.error is None
    _, envios, _ = decas.obtener(conn, res.borrador.id)
    if leido and r.respaldo:
        lineas.append(e(captura.AVISO_RESPALDO))
    if leido:
        peso = captura.peso_leido(r.peso_kg.valor)
        campos: list[tuple[str, str | None, str]] = [
            ("Origen", r.origen.valor, r.origen.confianza),
            ("Destino", r.destino.valor, r.destino.confianza),
            ("Naturaleza", r.naturaleza.valor, r.naturaleza.confianza),
            ("Peso", _peso(peso, None) if peso is not None else None, r.peso_kg.confianza),
            ("Nº de albarán", r.numero_albaran.valor, r.numero_albaran.confianza),
            ("Hora de carga", r.hora_carga.valor, r.hora_carga.confianza),
            ("Fecha", _fmt_fecha(r.fecha.valor), r.fecha.confianza),
        ]
        for etiqueta, valor, confianza in campos:
            if etiqueta == "Destino" and res.destino_regla and envios:
                lineas.append(f"Destino: {e(envios[-1].destino)} (regla del vehículo)")
            elif valor:
                lineas.append(f"{etiqueta}: {e(valor)} ({confianza})")
            else:
                lineas.append(f"{etiqueta}: sin leer")
    if res.cargador is not None and res.origen_cargador == "regla":
        lineas.append(f"Cargador: {e(res.cargador.razon_social)} (regla del vehículo)")
    elif res.cargador is not None and res.origen_cargador == "persona":
        lineas.append(f"Cargador: {e(res.cargador.razon_social)} (elegido en la app)")
    elif res.cargador is not None:
        lineas.append(f"Cargador sugerido: {e(res.cargador.razon_social)} ({res.confianza_cargador})")
    else:
        extra = f" (en la foto pone «{e(r.cargador_texto.valor)}»)" if leido and r.cargador_texto.valor else ""
        lineas.append(f"Cargador: sin identificar, elígelo en la app{extra}")
    if len(envios) > 1:
        lineas.append(f"\n<b>Resumen del DeCA: {len(envios)} movimientos</b>")
        lineas += [_linea_envio(env) for env in envios]
    for aviso in res.avisos:
        lineas.append(f"Aviso: {e(aviso)}")
    url = f"{settings.base_url.rstrip('/')}/decas/{res.borrador.id}/editar"
    lineas.append(f'\n<a href="{e(url)}">Revisa y genera el DeCA en la app</a>')
    return "\n".join(lineas)


def _procesar_foto(conn: sqlite3.Connection, settings: Settings, chat_id: str, mensaje: dict[str, Any],
                   file_id: str) -> None:
    usuario = fichas.usuario_por_chat_telegram(conn, chat_id)
    if usuario is None:
        enviar_mensaje(settings, chat_id, FOTO_SIN_VINCULAR)
        return
    datos, error = descargar_archivo(settings, file_id)
    if datos is None:
        log.warning("Foto de %s sin descargar: %s", usuario.usuario, error)
        enviar_mensaje(settings, chat_id, FOTO_GRANDE if error and "máximo" in error else FOTO_SIN_DESCARGA)
        return
    # ¿Lleva el QR de un DeCA ajeno (también en un álbum: varios albaranes de un cargador que emite su DeCA son
    # varios DeCA suyos)?
    # Si la URL da un DeCA se guarda y ahí termina; si tenía URL pero no daba un PDF, la foto
    # sigue como albarán sin más aviso (un albarán puede llevar su propio QR).
    try:
        qr = terceros.importar_desde_foto(conn, settings, usuario, datos)
    except Exception:
        log.warning("Fallo importando el DeCA de tercero de %s", usuario.usuario, exc_info=True)
        enviar_mensaje(settings, chat_id, TERCERO_ERROR)
        return
    if qr.tercero is not None:
        _responder_importacion(conn, settings, chat_id, qr.tercero)
        return
    comprobar_qr = "sin qr" not in str(mensaje.get("caption", "")).lower()  # escape para un QR que no es DeCA
    media_group = mensaje.get("media_group_id")
    grupo = str(media_group) if media_group else None
    try:
        with _candado_album(grupo) or nullcontext():
            deca_id = captura.borrador_de_album(conn, usuario, grupo) if grupo else None
            res = None
            if deca_id is not None:
                try:
                    res = captura.adjuntar_foto_a_borrador(conn, settings, usuario, deca_id, datos, grupo,
                                                           comprobar_qr=comprobar_qr)
                    titulo = f"Albarán {len(res.fotos)} añadido al borrador"
                except decas.TransicionInvalida:  # oficina lo generó mientras llegaba esta foto
                    log.info("Borrador %s generado durante el álbum: la foto abre otro borrador", deca_id)
            if res is None:
                res = captura.crear_borrador_desde_fotos(conn, settings, usuario, [datos], media_group=grupo,
                                                         comprobar_qr=comprobar_qr)
                titulo = "Borrador creado"
    except captura.SinCargadores:
        log.warning("Foto de %s sin borrador: no hay cargadores activos", usuario.usuario)
        enviar_mensaje(settings, chat_id, FOTO_SIN_CARGADORES)
        return
    except captura.DemasiadosAlbaranes:
        log.info("Foto de %s no añadida: el borrador ya tiene el máximo de albaranes", usuario.usuario)
        enviar_mensaje(settings, chat_id, FOTO_MAXIMO)
        return
    except captura.FotoRepetida:
        log.info("Foto de %s repetida en su borrador: no se añade", usuario.usuario)
        enviar_mensaje(settings, chat_id, FOTO_REPETIDA)
        return
    except captura.QrIlegible as e:
        papel = isinstance(e, captura.QrIlegibleDecaPapel)
        log.info("Foto de %s con QR ilegible: %s", usuario.usuario,
                 "albarán con DeCA del cargador, vale el papel" if papel else "se pide repetirla")
        enviar_mensaje(settings, chat_id, captura.MENSAJE_QR_DECA_PAPEL if papel else FOTO_QR_ILEGIBLE)
        return
    except captura.FotoInvalida as e:
        log.warning("Foto de %s ilegible: %s", usuario.usuario, e)
        enviar_mensaje(settings, chat_id, FOTO_ILEGIBLE)
        return
    except Exception:
        log.warning("Fallo creando el borrador desde la foto de %s", usuario.usuario, exc_info=True)
        enviar_mensaje(settings, chat_id, FOTO_ERROR)
        return
    log.info("%s por Telegram (borrador %s, usuario %s)", titulo, res.borrador.id, usuario.usuario)
    enviar_mensaje(settings, chat_id, texto_captura(conn, settings, res, titulo))


# ---------------------------------------------------------------- update del webhook


def procesar_update(conn: sqlite3.Connection, settings: Settings, update: dict[str, Any]) -> None:
    """Atiende un update del webhook. Solo chats privados: comandos, foto del albarán, o foto del QR /
    URL / PDF de un DeCA de tercero; un chat no vinculado solo recibe instrucciones, nunca datos (ni se
    descarga lo que manda)."""
    mensaje = update.get("message")
    if not isinstance(mensaje, dict):
        return
    chat = mensaje.get("chat") or {}
    if not isinstance(chat, dict):
        return
    chat_id = str(chat.get("id", "")).strip()
    if not chat_id:
        return
    if chat.get("type") != "private":
        # Grupos: solo /hoy en el grupo de oficina configurado (todos los DeCA del día)
        texto = mensaje.get("text")
        grupo = settings.telegram_oficina_chat_id.strip()
        if grupo and chat_id == grupo and isinstance(texto, str) and texto.strip().split("@", 1)[0].lower() == "/hoy":
            enviar_mensaje(settings, chat_id, texto_hoy(conn, settings, None))
        return
    documento = mensaje.get("document")
    if (isinstance(documento, dict) and documento.get("mime_type") == "application/pdf"
            and isinstance(documento.get("file_id"), str)):
        _procesar_pdf(conn, settings, chat_id, documento)
        return
    file_id, problema = _imagen_del_mensaje(mensaje)
    if file_id is not None:
        _procesar_foto(conn, settings, chat_id, mensaje, file_id)
        return
    if problema is not None:
        vinculado = fichas.usuario_por_chat_telegram(conn, chat_id) is not None
        enviar_mensaje(settings, chat_id, problema if vinculado else FOTO_SIN_VINCULAR)
        return
    texto = mensaje.get("text")
    if not isinstance(texto, str):
        return
    partes = texto.strip().split()
    comando = partes[0].split("@", 1)[0].lower() if partes else ""

    if comando == "/start":
        if len(partes) > 1 and _start_bloqueado(chat_id):
            log.warning("Vinculación de Telegram bloqueada por intentos fallidos (chat %s)", chat_id)
            enviar_mensaje(settings, chat_id, DEMASIADOS_INTENTOS)
            return
        usuario = fichas.usuario_por_codigo_telegram(conn, partes[1]) if len(partes) > 1 else None
        if usuario is None:
            if len(partes) > 1:
                _anotar_start_fallido(chat_id)
            enviar_mensaje(settings, chat_id, INSTRUCCIONES)
            return
        antes = auditoria.instantanea_ficha(conn, "usuarios", usuario.id)
        usuario = fichas.vincular_telegram(conn, usuario.id, chat_id)
        auditoria.registrar_ficha(conn, accion="vincular_telegram_usuarios", usuario=usuario, tabla="usuarios",
                                  ficha_id=usuario.id, antes=antes)
        log.info("Chat de Telegram vinculado al usuario %s", usuario.usuario)
        enviar_mensaje(settings, chat_id,
                       f"Vinculado como {html.escape(usuario.nombre)} ({usuario.rol}).\n\n{AYUDA}")
        return

    if comando == "/hoy":
        usuario = fichas.usuario_por_chat_telegram(conn, chat_id)
        if usuario is None:
            enviar_mensaje(settings, chat_id, INSTRUCCIONES)
            return
        enviar_mensaje(settings, chat_id, texto_hoy(conn, settings, usuario))
        return

    if comando == "/pin":
        usuario = fichas.usuario_por_chat_telegram(conn, chat_id)
        if usuario is None:
            enviar_mensaje(settings, chat_id, INSTRUCCIONES)
            return
        pin = fichas.restablecer_pin(conn, usuario)
        log.info("PIN restablecido por Telegram para %s", usuario.usuario)  # nunca el PIN
        enviar_mensaje(settings, chat_id,
                       f"Tu PIN nuevo es <code>{pin}</code>. Entra con tu usuario "
                       f"<b>{html.escape(usuario.usuario)}</b>; se han cerrado tus sesiones abiertas. "
                       "Oficina puede cambiarlo desde tu ficha.")
        return

    url = _URL_EN_TEXTO.search(texto)
    if url is not None and not comando.startswith("/"):
        usuario = fichas.usuario_por_chat_telegram(conn, chat_id)
        if usuario is None:
            enviar_mensaje(settings, chat_id, PDF_SIN_VINCULAR)
            return
        _tercero_desde_url(conn, settings, chat_id, usuario, url.group(0).rstrip(".,;)>"))
        return

    enviar_mensaje(settings, chat_id, AYUDA)


def procesar_update_en_segundo_plano(settings: Settings, update: dict[str, Any]) -> None:
    """Para ``BackgroundTasks`` del webhook: conexión propia y ningún error hacia arriba."""
    try:
        conn = db.connect(settings)
        try:
            procesar_update(conn, settings, update)
        finally:
            conn.close()
    except Exception:
        log.exception("Fallo inesperado procesando un update de Telegram")

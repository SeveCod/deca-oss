"""Vigilancia: avisa a oficina por Telegram cuando la lectura de albaranes falla en bloque o se repite, cuando
la tarea diaria, la copia de la BD o la copia completa (si está configurada) llevan más de un día sin ejecutarse,
cuando la cola de avisos de Telegram no avanza y cuando el login frena a un usuario por PIN fallidos desde varias IP.

Si no salta ninguna regla, hace un GET a ``HEARTBEAT_URL`` (latido para un monitor externo): si el planificador se
para o algo falla, el latido falta y el monitor avisa, también sin Telegram.

`/healthz` no la ve (el 20-10-2026 la lectura estuvo caída casi 2 h con la web en 200). Se deduce de las
propias fotos: sin tablas nuevas, y la auditoría (append-only) hace de memoria para no repetir el aviso
antes de ``ESPERA_MIN``. Nivel, no flanco: mientras siga roto, vuelve a avisar cada ``ESPERA_MIN``.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta

import httpx

from deca.config import Settings
from deca.services import auditoria, notificaciones, telegram
from deca.services.tareas import ACCION_COPIA, ACCION_COPIA_COMPLETA, ACCION_TAREA_DIARIA
from deca.tiempo import ahora_utc, iso_utc, parse_iso

log = logging.getLogger("deca.vigilancia")

FOTOS_FALLIDAS = 3  # fotos seguidas sin lectura útil
VENTANA_LECTURA_MIN = 60  # solo cuentan las fotos de la última hora
BORRADORES_REPETIDOS = 3  # borradores abiertos por la misma persona...
VENTANA_REPETIDOS_MIN = 15  # ...en este tiempo: está reintentando sin que funcione
ESPERA_MIN = 30
HORAS_SIN_TAREA = 26  # tarea diaria y copia: una vez al día, con margen
ESPERA_TAREAS_MIN = 360  # mientras sigan sin correr, recordatorio cada 6 h (no cada 30 min)
ACCION = "alerta_vigilancia"

_SIN_LECTURA = "(f.extraccion_json IS NULL OR json_extract(f.extraccion_json, '$.error') IS NOT NULL)"


def _hace(ahora: datetime, minutos: int) -> str:
    return iso_utc(ahora - timedelta(minutes=minutos))


def lectura_fallida(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    """Las últimas ``FOTOS_FALLIDAS`` fotos de la última hora, todas sin lectura útil."""
    filas = conn.execute(
        f"SELECT {_SIN_LECTURA} AS fallo, json_extract(f.extraccion_json, '$.error') AS error FROM fotos f "
        "WHERE f.subido_en >= ? ORDER BY f.id DESC LIMIT ?",
        (_hace(ahora, VENTANA_LECTURA_MIN), FOTOS_FALLIDAS),
    ).fetchall()
    if len(filas) < FOTOS_FALLIDAS or not all(f["fallo"] for f in filas):
        return None
    causa = filas[0]["error"] or "sin lectura"
    return f"La lectura de albaranes falla: las últimas {FOTOS_FALLIDAS} fotos no se han podido leer ({causa})."


def reintentos(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    """Una persona con ``BORRADORES_REPETIDOS`` borradores abiertos en ``VENTANA_REPETIDOS_MIN`` minutos."""
    fila = conn.execute(
        "SELECT u.nombre AS nombre, COUNT(DISTINCT f.deca_id) AS n FROM fotos f "
        "JOIN decas d ON d.id = f.deca_id AND d.estado = 'borrador' JOIN usuarios u ON u.id = f.subido_por "
        "WHERE f.subido_en >= ? GROUP BY f.subido_por HAVING n >= ? ORDER BY n DESC LIMIT 1",
        (_hace(ahora, VENTANA_REPETIDOS_MIN), BORRADORES_REPETIDOS),
    ).fetchone()
    if fila is None:
        return None
    return (f"{fila['nombre']} ha abierto {fila['n']} borradores en {VENTANA_REPETIDOS_MIN} min: "
            "puede que repita fotos porque la lectura no le funciona.")


def ultima_ejecucion(conn: sqlite3.Connection, accion: str) -> datetime | None:
    fila = conn.execute("SELECT MAX(fecha_hora) FROM auditoria WHERE accion = ?", (accion,)).fetchone()
    return parse_iso(fila[0]) if fila and fila[0] else None


def _sin_ejecutar(conn: sqlite3.Connection, ahora: datetime, accion: str) -> str | None:
    """Fecha de la última ejecución si pasa de ``HORAS_SIN_TAREA``. Sin ninguna, cuenta desde el primer usuario
    (una instalación nueva tiene un día de margen); sin usuarios, nada."""
    desde = ultima_ejecucion(conn, accion)
    if desde is None:
        fila = conn.execute("SELECT MIN(creado_en) FROM usuarios").fetchone()
        if not fila or not fila[0]:
            return None
        inicio = parse_iso(fila[0])
        return "nunca" if ahora - inicio > timedelta(hours=HORAS_SIN_TAREA) else None
    return iso_utc(desde) if ahora - desde > timedelta(hours=HORAS_SIN_TAREA) else None


def tarea_diaria_parada(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    cuando = _sin_ejecutar(conn, ahora, ACCION_TAREA_DIARIA)
    if cuando is None:
        return None
    return (f"La tarea diaria no se ejecuta desde {cuando} (UTC): no se retiran las URL públicas vencidas ni se "
            "purga lo que supera la retención. Revisa el cron o el servicio de tareas.")


def copia_parada(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    cuando = _sin_ejecutar(conn, ahora, ACCION_COPIA)
    if cuando is None:
        return None
    return f"No hay copia de la BD desde {cuando} (UTC). Revisa la orden backup (cron o servicio de tareas)."


def copia_completa_parada(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    """Solo cuenta con ``BACKUP_EXTERNO_CERTIFICADO`` puesto (``vigilar`` la omite si no)."""
    cuando = _sin_ejecutar(conn, ahora, ACCION_COPIA_COMPLETA)
    if cuando is None:
        return None
    return (f"No hay copia completa cifrada (PDF, fotos y BD) desde {cuando} (UTC). Revisa la orden backup-externo "
            "(cron o servicio de tareas) y el certificado de BACKUP_EXTERNO_CERTIFICADO.")


def cola_parada(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    """Avisos de Telegram que debían haber salido hace más de ``ESPERA_MIN`` minutos: ``telegram-cola`` no corre
    (los reintentos fallidos aplazan ``proximo_intento_en``, así que no cuentan como atasco)."""
    n = conn.execute("SELECT COUNT(*) FROM notificaciones WHERE estado = 'pendiente' AND proximo_intento_en < ?",
                     (_hace(ahora, ESPERA_MIN),)).fetchone()[0]
    if not n:
        return None
    return (f"Hay {n} avisos de Telegram sin enviar desde hace más de {ESPERA_MIN} min: la orden telegram-cola no "
            "se ejecuta. Revisa el cron o el servicio de tareas.")


def login_frenado(conn: sqlite3.Connection, ahora: datetime) -> str | None:
    """Algún usuario ha llegado al freno por usuario del login en los últimos ``ESPERA_MIN`` minutos: muchos PIN
    fallidos desde varias IP, que es lo que hace quien prueba PIN en vez de quien se equivoca."""
    usuarios = [f[0] for f in conn.execute(
        "SELECT DISTINCT json_extract(despues_json, '$.usuario') FROM auditoria"
        " WHERE accion = ? AND fecha_hora >= ? ORDER BY 1",
        (auditoria.ACCION_LOGIN_FRENADO, _hace(ahora, ESPERA_MIN)),
    )]
    if not usuarios:
        return None
    return (f"Demasiados PIN fallidos desde varias IP para {', '.join(usuarios)}: alguien puede estar probando PIN. "
            "Quien ya entró desde su móvil sigue entrando; si no es normal, cambia ese PIN desde su ficha.")


_REGLAS = {"lectura": lectura_fallida, "reintentos": reintentos, "tarea_diaria": tarea_diaria_parada,
           "copia": copia_parada, "copia_completa": copia_completa_parada, "cola": cola_parada, "login": login_frenado}
_ESPERAS_MIN = {"tarea_diaria": ESPERA_TAREAS_MIN, "copia": ESPERA_TAREAS_MIN, "copia_completa": ESPERA_TAREAS_MIN}
# Fallos de la máquina, no de personas: mientras salte alguna no hay latido. Los reintentos de un conductor o un
# login frenado no son «la app está mal» y no deben levantar la alerta del monitor.
_SIN_LATIDO = {"app", "lectura", "tarea_diaria", "copia", "copia_completa", "cola"}
LATIDO_TIMEOUT_S = 10.0


class _FiltroLatido(logging.Filter):
    """httpx registra cada petición con su URL (nivel INFO): la del latido lleva el token del monitor."""

    url = ""

    def filter(self, record: logging.LogRecord) -> bool:
        if self.url and self.url in (mensaje := record.getMessage()):
            record.msg, record.args = mensaje.replace(self.url, "<HEARTBEAT_URL>"), None
        return True


_filtro_latido = _FiltroLatido()
logging.getLogger("httpx").addFilter(_filtro_latido)


def latir(settings: Settings) -> bool:
    """GET a ``HEARTBEAT_URL``; devuelve si el monitor lo recibió. Sin URL, nada. Un fallo solo va al log (sin la
    URL): el monitor ya avisará por la falta de latido."""
    if not settings.heartbeat_url:
        return False
    _filtro_latido.url = settings.heartbeat_url
    try:
        with httpx.Client(timeout=LATIDO_TIMEOUT_S, follow_redirects=True) as client:
            client.get(settings.heartbeat_url).raise_for_status()
    except httpx.HTTPError as e:
        estado = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
        log.warning("El latido (HEARTBEAT_URL) no llegó al monitor: %s", estado)
        return False
    return True


def _motivo(r: httpx.Response) -> str:
    try:
        datos = r.json()
    except ValueError:
        return ""
    return str(datos.get("motivo", "")) if isinstance(datos, dict) else ""


def app_caida(settings: Settings) -> str | None:
    """La propia app no responde en ``APP_HEALTHZ_URL`` (caída, BD ilegible o ráfaga de 5xx: 503). Sin URL, no se
    mira."""
    if not settings.app_healthz_url:
        return None
    try:
        with httpx.Client(timeout=LATIDO_TIMEOUT_S) as client:
            r = client.get(settings.app_healthz_url)
        if r.status_code == 200:
            return None
        if r.status_code == 503 and _motivo(r) == "errores":
            return ("La app está dando errores (varios 500/503 en 15 min): mira su log; si estaban emitiendo, "
                    "comprueba que los DeCA se guardaron.")
        motivo = f"HTTP {r.status_code}"
    except httpx.HTTPError as e:
        motivo = type(e).__name__
    return (f"La app no responde ({motivo} en /healthz): los conductores no pueden emitir. Revisa el servicio de "
            "la app y su log.")


def _avisado_hace_poco(conn: sqlite3.Connection, clave: str, ahora: datetime) -> bool:
    fila = conn.execute(
        "SELECT 1 FROM auditoria WHERE accion = ? AND fecha_hora >= ? AND json_extract(despues_json, '$.clave') = ?",
        (ACCION, _hace(ahora, _ESPERAS_MIN.get(clave, ESPERA_MIN)), clave),
    ).fetchone()
    return fila is not None


def vigilar(conn: sqlite3.Connection, settings: Settings, ahora: datetime | None = None) -> list[str]:
    """Evalúa las reglas y avisa a oficina de las que salten (salvo las ya avisadas hace poco).

    Devuelve los mensajes enviados. Si ningún chat lo recibe, no se anota y se reintenta en la siguiente pasada.
    """
    ahora = ahora or ahora_utc()
    enviados: list[str] = []
    chats: list[str] | None = None
    problemas = False
    resultados = [("app", app_caida(settings))] + [
        (clave, regla(conn, ahora)) for clave, regla in _REGLAS.items()
        if clave != "copia_completa" or settings.backup_externo_certificado.strip()]
    for clave, mensaje in resultados:
        problemas = problemas or (mensaje is not None and clave in _SIN_LATIDO)
        if mensaje is None or _avisado_hace_poco(conn, clave, ahora):
            continue
        log.warning("Vigilancia (%s): %s", clave, mensaje)
        if not settings.telegram_activo:
            continue
        if chats is None:
            chats = [c for _, c in notificaciones.destinatarios(conn, settings, None)]
        texto = f"⚠️ DeCA: {mensaje}"
        # sum, no any: any cortocircuita y dejaría sin aviso a los demás chats
        if sum(telegram.enviar_mensaje(settings, chat, texto) for chat in chats):
            auditoria.registrar(conn, deca_id=None, accion=ACCION, usuario=None, antes=None,
                                despues={"clave": clave, "mensaje": mensaje})
            enviados.append(mensaje)
    # Nivel: mientras haya un problema (aunque ya se avisara por Telegram) no hay latido y el monitor sigue en alerta
    if not problemas:
        latir(settings)
    return enviados

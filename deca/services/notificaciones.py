"""Cola de avisos de Telegram: una fila de ``notificaciones`` por chat destino.

Generar, modificar, anular e importar solo **encolan**, dentro de su misma transacción: Telegram nunca
bloquea ni retrasa un DeCA. El envío lo hace ``telegram.procesar_cola`` (tras la petición y por cron
cada minuto), con reintentos. Este módulo no importa ``decas`` ni ``telegram`` (lo usa ``decas``).

Destinos: el conductor asignado (si tiene chat), el grupo de oficina (``TELEGRAM_OFICINA_CHAT_ID``) y los
usuarios de oficina vinculados, sin repetir chat. Sin Telegram activo no se encola nada.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Literal

from deca.config import Settings
from deca.services import fichas
from deca.tiempo import ahora_utc, iso_utc

Tipo = Literal["generado", "modificado", "anulado", "importado", "validacion_error", "asignado"]

MAX_INTENTOS = 5
ESPERAS_MIN = (1, 2, 4, 8)  # espera tras el fallo n.º 1, 2, 3 y 4
RESERVA_MIN = 10  # una fila «enviando» más vieja que esto (proceso caído) vuelve a «pendiente»


def destinatarios(conn: sqlite3.Connection, settings: Settings, conductor_id: int | None
                  ) -> list[tuple[int | None, str]]:
    """``(usuario_id, chat_id)``: el conductor, el grupo de oficina y los usuarios de oficina vinculados;
    sin repetir chat."""
    lista: list[tuple[int | None, str]] = []

    def _poner(usuario_id: int | None, chat: str | None) -> None:
        if chat and all(c != chat for _, c in lista):
            lista.append((usuario_id, chat))

    if conductor_id is not None:
        conductor = fichas.obtener_usuario(conn, conductor_id)  # existe: FK sobre usuarios
        if conductor.activo:
            _poner(conductor.id, conductor.telegram_chat_id)
    _poner(None, settings.telegram_oficina_chat_id.strip() or None)
    for u in fichas.listar_usuarios(conn, rol="oficina"):
        _poner(u.id, u.telegram_chat_id)
    return lista


def encolar(
    conn: sqlite3.Connection,
    settings: Settings,
    tipo: Tipo,
    chats: list[tuple[int | None, str]],
    *,
    deca_id: int | None = None,
    tercero_id: int | None = None,
    datos: dict[str, Any] | None = None,
) -> int:
    """Inserta una fila pendiente por chat; devuelve cuántas. No abre transacción: va en la del cambio."""
    if not settings.telegram_activo:
        return 0
    ahora = iso_utc(ahora_utc())
    for usuario_id, chat in chats:
        conn.execute(
            "INSERT INTO notificaciones (deca_id, tercero_id, chat_id, usuario_id, tipo, datos_json,"
            " proximo_intento_en, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (deca_id, tercero_id, chat, usuario_id, tipo,
             json.dumps(datos, ensure_ascii=False) if datos else None, ahora, ahora),
        )
    return len(chats)


def encolar_deca(conn: sqlite3.Connection, settings: Settings, deca_id: int, tipo: Tipo,
                 motivo: str | None = None) -> int:
    fila = conn.execute("SELECT conductor_id FROM decas WHERE id = ?", (deca_id,)).fetchone()
    chats = destinatarios(conn, settings, fila["conductor_id"] if fila else None)
    return encolar(conn, settings, tipo, chats, deca_id=deca_id, datos={"motivo": motivo} if motivo else None)


# ---------------------------------------------------------------- procesado (lo usa telegram.py)


def reservar(conn: sqlite3.Connection, ahora: datetime, limite: int = 10,
             espera_oficina: timedelta = timedelta(0)) -> list[sqlite3.Row]:
    """Filas vencidas, ya marcadas ``enviando`` de forma atómica (cron y petición no envían dos veces).

    Lote corto: 10 filas × 2 envíos × 20 s de timeout caben de sobra en la reserva de ``RESERVA_MIN``;
    con un lote mayor la reserva caducaba a medio enviar y otro proceso reenviaba.

    Los chats que no son de un conductor (grupo y usuarios de oficina) esperan a que su último aviso
    pendiente tenga ``espera_oficina``: así una tanda de DeCA generados seguidos sale junta y ordenada por
    fecha de transporte, no por orden de generación (petición de oficina). Solo ordena dentro de la tanda:
    un aviso que llega después, o un reintento, sale detrás aunque su fecha sea anterior."""
    ahora_s = iso_utc(ahora)
    conn.execute("UPDATE notificaciones SET estado = 'pendiente' WHERE estado = 'enviando'"
                 " AND proximo_intento_en <= ?", (ahora_s,))
    candidatas = conn.execute(
        "SELECT n.id FROM notificaciones n"
        " LEFT JOIN usuarios u ON u.id = n.usuario_id"
        " LEFT JOIN decas d ON d.id = n.deca_id"
        " LEFT JOIN decas_terceros t ON t.id = n.tercero_id"
        " WHERE n.estado = 'pendiente' AND n.proximo_intento_en <= ?"
        "   AND (u.rol = 'conductor' OR NOT EXISTS (SELECT 1 FROM notificaciones m WHERE m.chat_id = n.chat_id"
        "        AND m.estado = 'pendiente' AND m.creado_en > ?))"
        " ORDER BY COALESCE(d.fecha_transporte, t.fecha_transporte, substr(n.creado_en, 1, 10)), n.id LIMIT ?",
        (ahora_s, iso_utc(ahora - espera_oficina), limite),
    ).fetchall()
    reserva = iso_utc(ahora + timedelta(minutes=RESERVA_MIN))
    return [conn.execute("SELECT * FROM notificaciones WHERE id = ?", (c["id"],)).fetchone()
            for c in candidatas if reclamar(conn, c["id"], reserva)]


def reclamar(conn: sqlite3.Connection, notificacion_id: int, reserva: str) -> bool:
    """Pasa la fila a ``enviando`` solo si sigue ``pendiente``: si otro proceso (cron o petición) la
    reclamó entre la consulta y aquí, devuelve False y no se envía dos veces."""
    cur = conn.execute("UPDATE notificaciones SET estado = 'enviando', proximo_intento_en = ?"
                       " WHERE id = ? AND estado = 'pendiente'", (reserva, notificacion_id))
    return cur.rowcount == 1


def marcar_enviada(conn: sqlite3.Connection, notificacion_id: int, ahora: datetime) -> None:
    conn.execute("UPDATE notificaciones SET estado = 'enviado', enviado_en = ?, intentos = intentos + 1,"
                 " ultimo_error = NULL WHERE id = ? AND estado = 'enviando'", (iso_utc(ahora), notificacion_id))


def aplazar(conn: sqlite3.Connection, ids: list[int], hasta: datetime, error: str | None = None) -> None:
    """Devuelve filas reservadas a ``pendiente`` sin gastar intento (Telegram pidió esperar: 429)."""
    for i in ids:
        conn.execute("UPDATE notificaciones SET estado = 'pendiente', proximo_intento_en = ?,"
                     " ultimo_error = coalesce(?, ultimo_error) WHERE id = ? AND estado = 'enviando'",
                     (iso_utc(hasta), error[:500] if error else None, i))


def marcar_fallida(conn: sqlite3.Connection, fila: sqlite3.Row, error: str, ahora: datetime) -> str:
    """Suma un intento; tras el 5.º queda en ``error``. Devuelve el estado nuevo."""
    intentos = int(fila["intentos"]) + 1
    if intentos >= MAX_INTENTOS:
        estado, proximo = "error", ahora
    else:
        estado = "pendiente"
        proximo = ahora + timedelta(minutes=ESPERAS_MIN[intentos - 1])
    conn.execute("UPDATE notificaciones SET estado = ?, intentos = ?, ultimo_error = ?, proximo_intento_en = ?"
                 " WHERE id = ? AND estado = 'enviando'", (estado, intentos, error[:500], iso_utc(proximo), fila["id"]))
    return estado


def con_error(conn: sqlite3.Connection, limite: int = 20) -> list[sqlite3.Row]:
    """Avisos que agotaron los reintentos (panel de oficina)."""
    return conn.execute("SELECT * FROM notificaciones WHERE estado = 'error' ORDER BY id DESC LIMIT ?",
                        (limite,)).fetchall()

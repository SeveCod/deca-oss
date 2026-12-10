"""Registro de auditoría append-only (los triggers de la BD impiden UPDATE y DELETE)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from deca.models import Usuario
from deca.tiempo import ahora_iso

USUARIO_SISTEMA = "sistema"
ACCION_LOGIN_FRENADO = "login_frenado"  # la anota el login web; la vigilancia avisa de ella a oficina


def _json(datos: dict[str, Any] | None) -> str | None:
    if datos is None:
        return None
    return json.dumps(datos, ensure_ascii=False, default=str)


def registrar(
    conn: sqlite3.Connection,
    *,
    deca_id: int | None,
    accion: str,
    usuario: Usuario | None,
    antes: dict[str, Any] | None,
    despues: dict[str, Any] | None,
) -> None:
    """Inserta una línea; ``usuario=None`` se registra como «sistema» (tareas programadas)."""
    conn.execute(
        "INSERT INTO auditoria (deca_id, accion, usuario_id, usuario, fecha_hora, antes_json, despues_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            deca_id,
            accion,
            usuario.id if usuario else None,
            usuario.usuario if usuario else USUARIO_SISTEMA,
            ahora_iso(),
            _json(antes),
            _json(despues),
        ),
    )


# Cambios de fichas (sin DeCA: ``deca_id`` NULL). La instantánea nunca lleva secretos: ni el hash del PIN, ni el
# token del enlace del cargador, ni el código de vinculación de Telegram (solo si existen).
_TABLAS_FICHA = ("cargadores", "vehiculos", "usuarios")
_SECRETOS_FICHA = ("pin_hash", "enlace_token", "telegram_codigo")


def instantanea_ficha(conn: sqlite3.Connection, tabla: str, ficha_id: int) -> dict[str, Any] | None:
    if tabla not in _TABLAS_FICHA:
        raise ValueError(f"No es una tabla de fichas: {tabla}")
    fila = conn.execute(f"SELECT * FROM {tabla} WHERE id = ?", (ficha_id,)).fetchone()
    if fila is None:
        return None
    datos: dict[str, Any] = {"ficha": tabla}
    for clave in fila.keys():
        if clave in _SECRETOS_FICHA:
            if clave == "enlace_token":
                datos["con_enlace"] = fila[clave] is not None
        else:
            datos[clave] = fila[clave]
    return datos


def registrar_ficha(
    conn: sqlite3.Connection, *, accion: str, usuario: Usuario | None, tabla: str, ficha_id: int,
    antes: dict[str, Any] | None,
) -> None:
    """Cambio de una ficha: ``antes`` es la instantánea previa (None en un alta); el después se toma ahora."""
    registrar(conn, deca_id=None, accion=accion, usuario=usuario, antes=antes,
              despues=instantanea_ficha(conn, tabla, ficha_id))


def listar(conn: sqlite3.Connection, deca_id: int) -> list[sqlite3.Row]:
    """Líneas de auditoría de un DeCA en orden cronológico (para la vista de detalle)."""
    return conn.execute(
        "SELECT * FROM auditoria WHERE deca_id = ? ORDER BY id", (deca_id,)
    ).fetchall()

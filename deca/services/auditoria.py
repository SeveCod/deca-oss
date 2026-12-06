"""Registro de auditoría append-only (los triggers de la BD impiden UPDATE y DELETE)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from deca.models import Usuario
from deca.tiempo import ahora_iso

USUARIO_SISTEMA = "sistema"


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


def listar(conn: sqlite3.Connection, deca_id: int) -> list[sqlite3.Row]:
    """Líneas de auditoría de un DeCA en orden cronológico (para la vista de detalle)."""
    return conn.execute(
        "SELECT * FROM auditoria WHERE deca_id = ? ORDER BY id", (deca_id,)
    ).fetchall()

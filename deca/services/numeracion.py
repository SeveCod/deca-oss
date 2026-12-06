"""Numeración de DeCA: ``AA-NNNNN`` con secuencia anual (``26-00001``)."""

from __future__ import annotations

import sqlite3
from datetime import date


def siguiente_numero(conn: sqlite3.Connection, hoy: date) -> str:
    """Siguiente número del año de ``hoy``.

    Debe llamarse dentro de la misma transacción (``BEGIN IMMEDIATE``) que inserta o actualiza el
    DeCA, para que dos generaciones simultáneas no obtengan el mismo número.
    """
    prefijo = f"{hoy:%y}-"
    fila = conn.execute(
        "SELECT MAX(numero) FROM decas WHERE numero LIKE ? AND length(numero) = 8",
        (prefijo + "%",),
    ).fetchone()
    ultimo = fila[0]
    n = int(ultimo[len(prefijo):]) + 1 if ultimo else 1
    return f"{prefijo}{n:05d}"

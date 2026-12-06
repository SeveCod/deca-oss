"""Numeración AA-NNNNN con secuencia anual."""

from __future__ import annotations

import sqlite3
from datetime import date

from deca.services.numeracion import siguiente_numero


def _insertar(conn: sqlite3.Connection, numero: str, usuario_id: int, cargador_id: int, version: int = 1) -> None:
    conn.execute(
        "INSERT INTO decas (numero, version, uuid_url, cargador_id, transportista_razon_social, transportista_nif,"
        " fecha_transporte, matricula_tractora, estado, creado_por, creado_en, modificado_en)"
        " VALUES (?, ?, ?, ?, 'S', 'N', '2026-01-01', 'M', 'generado', ?, 'x', 'x')",
        (numero, version, f"{numero}-{version}", cargador_id, usuario_id),
    )


def test_secuencia_y_cambio_de_anio(conn, usuario_oficina, cargador) -> None:  # type: ignore[no-untyped-def]
    assert siguiente_numero(conn, date(2026, 3, 1)) == "26-00001"
    _insertar(conn, "26-00001", usuario_oficina.id, cargador.id)
    assert siguiente_numero(conn, date(2026, 3, 1)) == "26-00002"
    _insertar(conn, "26-00002", usuario_oficina.id, cargador.id)
    _insertar(conn, "26-00002", usuario_oficina.id, cargador.id, version=2)  # versión no consume número
    assert siguiente_numero(conn, date(2026, 12, 31)) == "26-00003"
    assert siguiente_numero(conn, date(2027, 1, 1)) == "27-00001"
    _insertar(conn, "27-00001", usuario_oficina.id, cargador.id)
    assert siguiente_numero(conn, date(2026, 6, 1)) == "26-00003"
    assert siguiente_numero(conn, date(2027, 6, 1)) == "27-00002"


def test_ignora_borradores(conn, usuario_oficina, cargador) -> None:  # type: ignore[no-untyped-def]
    _insertar(conn, "BORRADOR-abcd1234", usuario_oficina.id, cargador.id)
    _insertar(conn, "26-00009", usuario_oficina.id, cargador.id)
    assert siguiente_numero(conn, date(2026, 5, 5)) == "26-00010"

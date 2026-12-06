"""La auditoría es append-only a nivel de BD y guarda usuario por id y por nombre."""

from __future__ import annotations

import json
import sqlite3

import pytest

from deca.services import auditoria


def test_update_y_delete_prohibidos(conn: sqlite3.Connection, usuario_oficina) -> None:  # type: ignore[no-untyped-def]
    auditoria.registrar(conn, deca_id=None, accion="prueba", usuario=usuario_oficina, antes=None, despues={"a": 1})
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE auditoria SET accion = 'otra'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM auditoria")
    assert conn.execute("SELECT COUNT(*) FROM auditoria").fetchone()[0] == 1


def test_registro_serializa_y_usuario(conn: sqlite3.Connection, usuario_oficina) -> None:  # type: ignore[no-untyped-def]
    from datetime import date

    auditoria.registrar(
        conn, deca_id=7, accion="generar", usuario=usuario_oficina,
        antes={"x": "Logística"}, despues={"fecha": date(2026, 10, 5)},
    )
    auditoria.registrar(conn, deca_id=7, accion="desactivar_url", usuario=None, antes=None, despues=None)
    filas = auditoria.listar(conn, 7)
    assert [f["accion"] for f in filas] == ["generar", "desactivar_url"]
    assert filas[0]["usuario_id"] == usuario_oficina.id and filas[0]["usuario"] == "ana"
    assert "Logística" in filas[0]["antes_json"]  # ensure_ascii=False
    assert json.loads(filas[0]["despues_json"]) == {"fecha": "2026-10-05"}
    assert filas[0]["fecha_hora"].endswith("Z")
    assert filas[1]["usuario_id"] is None and filas[1]["usuario"] == "sistema"
    assert filas[1]["antes_json"] is None

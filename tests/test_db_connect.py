"""``db.connect`` no deja la conexión abierta si falla al prepararla (BD dañada o de solo lectura): pasa en cada
petición web (``get_conn``) y en cada comando."""
from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from deca import db
from deca.config import Settings


def test_bd_danada_no_deja_la_conexion_abierta(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    abiertas: list[sqlite3.Connection] = []
    cerradas: list[sqlite3.Connection] = []

    class Espia(sqlite3.Connection):
        def close(self) -> None:
            cerradas.append(self)
            super().close()

    real = sqlite3.connect

    def conectar(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        c = real(*args, factory=Espia, **kwargs)
        abiertas.append(c)
        return c

    monkeypatch.setattr(db.sqlite3, "connect", conectar)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    settings.db_path.write_bytes(b"esto no es una base de datos SQLite" * 100)
    with pytest.raises(sqlite3.DatabaseError):
        db.connect(settings)
    assert abiertas and abiertas == cerradas

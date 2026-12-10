"""Valores por defecto por vehículo (esquema v2): migración incremental desde v1 y fichas."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from deca.db import VERSION_ESQUEMA, migrate
from deca.models import Cargador
from deca.services import fichas

# Tablas de la versión 1 tal como están en producción (sin las columnas de la regla del vehículo)
ESQUEMA_V1 = """
CREATE TABLE cargadores (
  id INTEGER PRIMARY KEY, razon_social TEXT NOT NULL, nif TEXT NOT NULL UNIQUE, domicilio TEXT NOT NULL,
  email TEXT, activo INTEGER NOT NULL DEFAULT 1, creado_en TEXT NOT NULL);
CREATE TABLE vehiculos (
  id INTEGER PRIMARY KEY, matricula TEXT NOT NULL UNIQUE,
  tipo TEXT NOT NULL CHECK (tipo IN ('tractora','semirremolque','rigido')),
  autorizacion_especial TEXT, activo INTEGER NOT NULL DEFAULT 1, creado_en TEXT NOT NULL);
CREATE TABLE usuarios (
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, usuario TEXT NOT NULL UNIQUE, pin_hash TEXT NOT NULL,
  rol TEXT NOT NULL CHECK (rol IN ('oficina','conductor')), activo INTEGER NOT NULL DEFAULT 1,
  vehiculo_habitual_id INTEGER REFERENCES vehiculos(id), creado_en TEXT NOT NULL);
CREATE TABLE fotos (
  id INTEGER PRIMARY KEY, deca_id INTEGER, ruta TEXT NOT NULL, sha256 TEXT NOT NULL,
  subido_por INTEGER NOT NULL REFERENCES usuarios(id), subido_en TEXT NOT NULL,
  modelo TEXT, extraccion_json TEXT);
CREATE TABLE envios (
  id INTEGER PRIMARY KEY, deca_id INTEGER NOT NULL, orden INTEGER NOT NULL, origen TEXT NOT NULL,
  destino TEXT NOT NULL, naturaleza TEXT NOT NULL, peso_kg REAL, magnitud_alternativa TEXT,
  foto_id INTEGER REFERENCES fotos(id));
CREATE TABLE decas (id INTEGER PRIMARY KEY);  -- reducida: la migración v12 le añade columnas
INSERT INTO cargadores (razon_social, nif, domicilio, creado_en)
  VALUES ('Piensos del Norte S.A.', 'A36000001', 'Fontelo', '2026-09-01T00:00:00Z');
INSERT INTO vehiculos (matricula, tipo, creado_en) VALUES ('1111CCC', 'tractora', '2026-09-01T00:00:00Z');
PRAGMA user_version = 1;
"""


def _columnas(conn: sqlite3.Connection) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(vehiculos)")}


def test_migracion_v1_a_v2_incremental_e_idempotente(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "v1.sqlite", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(ESQUEMA_V1)
    assert "cargador_defecto_id" not in _columnas(conn)

    migrate(conn)
    assert VERSION_ESQUEMA >= 2
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    assert {"cargador_defecto_id", "destino_defecto"} <= _columnas(conn)
    # Los datos existentes siguen ahí y las columnas nuevas nacen vacías
    veh = fichas.obtener_vehiculo_por_matricula(conn, "1111 ccc")
    assert veh is not None and veh.cargador_defecto_id is None and veh.destino_defecto is None

    migrate(conn)  # segunda vez: no falla ni cambia nada
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA

    # La FK de la columna añadida funciona
    actualizado = fichas.actualizar_vehiculo(conn, veh.id, cargador_defecto_id=1, destino_defecto="Fontelo")
    assert actualizado.cargador_defecto_id == 1 and actualizado.destino_defecto == "Fontelo"
    conn.close()


def test_migracion_a_medias_no_falla(tmp_path: Path) -> None:
    """Una columna ya añadida (p. ej. a mano) con user_version aún en 1 no rompe la migración."""
    conn = sqlite3.connect(tmp_path / "v1b.sqlite", isolation_level=None)
    conn.executescript(ESQUEMA_V1)
    conn.execute("ALTER TABLE vehiculos ADD COLUMN destino_defecto TEXT")
    migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    assert {"cargador_defecto_id", "destino_defecto"} <= _columnas(conn)
    conn.close()


def test_bd_nueva_queda_en_version_actual(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    assert {"cargador_defecto_id", "destino_defecto"} <= _columnas(conn)


def test_vehiculo_con_defaults(conn: sqlite3.Connection, cargador: Cargador) -> None:
    v = fichas.crear_vehiculo(conn, matricula="2222-bbb", tipo="tractora", cargador_defecto_id=cargador.id,
                              destino_defecto="  PIENOR, Outeiro s/n, 36999 Fontelo (Pontevedra) ")
    leido = fichas.obtener_vehiculo_por_matricula(conn, "2222 BBB")
    assert leido is not None and leido.id == v.id
    assert leido.cargador_defecto_id == cargador.id
    assert leido.destino_defecto == "PIENOR, Outeiro s/n, 36999 Fontelo (Pontevedra)"

    # Editar: quitar el cargador y el destino
    v2 = fichas.actualizar_vehiculo(conn, v.id, quitar_cargador_defecto=True, destino_defecto="")
    assert v2.cargador_defecto_id is None and v2.destino_defecto is None
    # Sin tocar nada, se conservan los otros campos
    v3 = fichas.actualizar_vehiculo(conn, v.id, cargador_defecto_id=cargador.id)
    assert v3.cargador_defecto_id == cargador.id and v3.matricula == "2222BBB"


def test_cargador_defecto_inexistente(conn: sqlite3.Connection) -> None:
    with pytest.raises(fichas.FichaError, match="no existe"):
        fichas.crear_vehiculo(conn, matricula="3333CCC", tipo="tractora", cargador_defecto_id=999)
    assert fichas.obtener_vehiculo_por_matricula(conn, "3333CCC") is None
    v = fichas.crear_vehiculo(conn, matricula="3333CCC", tipo="tractora")
    with pytest.raises(fichas.FichaError, match="no existe"):
        fichas.actualizar_vehiculo(conn, v.id, cargador_defecto_id=999)
    assert fichas.obtener_vehiculo_por_matricula(conn, "3333 ccc") == v


def test_obtener_vehiculo_por_matricula_inexistente(conn: sqlite3.Connection) -> None:
    assert fichas.obtener_vehiculo_por_matricula(conn, "0000XXX") is None

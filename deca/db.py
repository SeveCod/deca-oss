"""Acceso a SQLite: conexión, migraciones y transacciones explícitas.

La conexión se abre en modo autocommit (``isolation_level=None``): cada sentencia suelta se confirma
sola y las operaciones de varias sentencias se agrupan con ``transaccion(conn)``. Así la capa web
puede hacer lecturas y escrituras simples sin acordarse de ``commit()``.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from deca.config import Settings

log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
VERSION_ESQUEMA = 12

# Migraciones incrementales, en orden: (versión a la que llevan, pasos). Un paso es una columna
# nueva o una sentencia SQL idempotente (``CREATE … IF NOT EXISTS``), idéntica a la de ``schema.sql``.
# Una BD nueva aplica ``schema.sql`` completo (que ya las incluye) y salta directamente a
# ``VERSION_ESQUEMA``; una BD existente aplica solo las que le faltan. Cada columna se añade
# solo si no existe, así que repetir una migración a medias no falla.
Columna = tuple[str, str, str]  # (tabla, columna, definición SQL)
Paso = Columna | str
MIGRACIONES: list[tuple[int, list[Paso]]] = [
    (2, [
        ("vehiculos", "cargador_defecto_id", "INTEGER REFERENCES cargadores(id)"),
        ("vehiculos", "destino_defecto", "TEXT"),
    ]),
    # v3: bot de Telegram. El código de los usuarios existentes no se rellena aquí: lo crea
    # ``fichas.obtener_o_crear_codigo_telegram`` la primera vez que se muestra.
    (3, [
        ("usuarios", "telegram_chat_id", "TEXT"),
        ("usuarios", "telegram_codigo", "TEXT"),
    ]),
    # v4: foto del albarán enviada al bot. Las fotos de un álbum de Telegram llegan en mensajes
    # separados con el mismo ``media_group_id``: sirve para juntarlas en el mismo borrador.
    (4, [
        ("fotos", "telegram_media_group", "TEXT"),
    ]),
    # v5: DeCA de terceros y cola de Telegram. Mismo texto que en ``schema.sql`` (test).
    (5, [
        """CREATE TABLE IF NOT EXISTS decas_terceros (
  id INTEGER PRIMARY KEY, url_origen TEXT UNIQUE, sha256 TEXT NOT NULL,
  ruta_pdf TEXT, tamano_pdf INTEGER NOT NULL, redirecciones_json TEXT,  -- ruta_pdf NULL tras la purga
  cargador TEXT, cargador_nif TEXT, cargador_domicilio TEXT, transportista TEXT, transportista_nif TEXT,
  envios_json TEXT, autorizacion_especial TEXT, fecha_transporte TEXT,
  matricula_tractora TEXT, matricula_semirremolque TEXT, observaciones TEXT, modelo TEXT,
  validacion_estado TEXT NOT NULL CHECK (validacion_estado IN ('ok','aviso','error')),
  validacion_detalle TEXT NOT NULL,
  conductor_id INTEGER REFERENCES usuarios(id), guardado_por INTEGER NOT NULL REFERENCES usuarios(id),
  guardado_en TEXT NOT NULL, purgado_en TEXT)""",
        "CREATE INDEX IF NOT EXISTS idx_terceros_conductor ON decas_terceros(conductor_id, guardado_en)",
        "CREATE INDEX IF NOT EXISTS idx_terceros_sha ON decas_terceros(sha256)",
        """CREATE TABLE IF NOT EXISTS notificaciones (
  id INTEGER PRIMARY KEY, deca_id INTEGER REFERENCES decas(id), tercero_id INTEGER REFERENCES decas_terceros(id),
  chat_id TEXT NOT NULL, usuario_id INTEGER REFERENCES usuarios(id),
  tipo TEXT NOT NULL CHECK (tipo IN ('generado','modificado','anulado','importado','validacion_error','asignado')),
  datos_json TEXT,
  estado TEXT NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente','enviando','enviado','error')),
  intentos INTEGER NOT NULL DEFAULT 0, ultimo_error TEXT, proximo_intento_en TEXT NOT NULL,
  creado_en TEXT NOT NULL, enviado_en TEXT)""",
        "CREATE INDEX IF NOT EXISTS idx_notificaciones_pendientes ON notificaciones(estado, proximo_intento_en)",
    ]),
    # v6: sesiones revocables. La cookie lleva la versión; logout y cambio de PIN la suben.
    (6, [
        ("usuarios", "sesion_version", "INTEGER NOT NULL DEFAULT 0"),
    ]),
    # v7: semirremolque por defecto del vehículo (regla del vehículo, como el destino)
    (7, [
        ("vehiculos", "semirremolque_defecto", "TEXT"),
    ]),
    # v8: enlace privado del cargador (art. 8: su ejemplar, descargable durante la conservación)
    (8, [
        ("cargadores", "enlace_token", "TEXT"),
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_cargadores_enlace ON cargadores(enlace_token)",
    ]),
    # v9: nº de albarán por línea de envío (un DeCA por viaje con un movimiento por albarán)
    (9, [
        ("envios", "numero_albaran", "TEXT"),
    ]),
    # v10: hora de carga por línea de envío (dato interno: no sale en el PDF)
    (10, [
        ("envios", "hora_carga", "TEXT"),
    ]),
    # v11: carga útil máxima por vehículo (solo avisa al revisar). Solo esquema: el valor de cada vehículo se pone
    # en su ficha
    (11, [
        ("vehiculos", "carga_util_max_kg", "REAL"),
    ]),
    # v12: datos del cargador congelados al emitir. Los DeCA ya emitidos no se rellenan (su ficha puede haber
    # cambiado desde entonces): siguen mostrando la ficha viva
    (12, [
        ("decas", "cargador_razon_social", "TEXT"),
        ("decas", "cargador_nif", "TEXT"),
        ("decas", "cargador_domicilio", "TEXT"),
    ]),
]


def connect(settings: Settings) -> sqlite3.Connection:
    """Abre la BD de ``settings.db_path`` (crea la carpeta si falta) con FK y WAL activados."""
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
    except sqlite3.Error:  # BD dañada o de solo lectura: no dejar la conexión abierta
        conn.close()
        raise
    return conn


def _columnas(conn: sqlite3.Connection, tabla: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({tabla})")}


def migrate(conn: sqlite3.Connection) -> None:
    """Deja la BD en ``VERSION_ESQUEMA``.

    ``user_version == 0`` (BD vacía): aplica ``schema.sql`` completo. Si no, aplica en orden las
    migraciones de ``MIGRACIONES`` con versión mayor que la actual, cada una en su transacción
    junto con el ``PRAGMA user_version`` correspondiente. Idempotente.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= VERSION_ESQUEMA:
        return
    if version == 0:
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {VERSION_ESQUEMA};\nCOMMIT;")
        conn.execute("PRAGMA foreign_keys = ON")
        log.info("Esquema aplicado (user_version=%s)", VERSION_ESQUEMA)
        return
    for destino, pasos in MIGRACIONES:
        if destino <= version:
            continue
        with transaccion(conn):
            for paso in pasos:
                if isinstance(paso, str):
                    conn.execute(paso)
                    continue
                tabla, columna, definicion = paso
                if columna not in _columnas(conn, tabla):
                    conn.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")
            conn.execute(f"PRAGMA user_version = {destino}")
        log.info("Migración aplicada (user_version %s -> %s)", version, destino)
        version = destino


@contextmanager
def transaccion(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """``BEGIN IMMEDIATE`` … ``COMMIT``; ante excepción ``ROLLBACK`` y relanza.

    Si ya hay una transacción abierta, se integra en ella (no anida ni confirma).
    """
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")

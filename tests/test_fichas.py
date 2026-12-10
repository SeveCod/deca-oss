"""Fichas de cargadores, vehículos y usuarios: alta, edición, baja lógica, unicidad."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from deca.auth import verify_pin
from deca.config import Settings
from deca.db import migrate
from deca.services import fichas


def test_migrate_idempotente_y_version(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    migrate(conn)  # segunda vez no hace nada ni falla
    tablas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"cargadores", "vehiculos", "usuarios", "decas", "envios", "fotos", "auditoria",
            "decas_terceros"} <= tablas


def test_cargador_alta_edicion_baja(conn: sqlite3.Connection) -> None:
    c = fichas.crear_cargador(conn, razon_social=" Frío Ejemplo S.L. ", nif="b-00 000 026", domicilio="Vigo")
    assert c.nif == "B00000026" and c.razon_social == "Frío Ejemplo S.L." and c.activo
    c2 = fichas.actualizar_cargador(conn, c.id, domicilio="Rúa Nova 3, Vigo", email="a@b.test")
    assert c2.domicilio == "Rúa Nova 3, Vigo" and c2.email == "a@b.test" and c2.nif == "B00000026"
    fichas.baja_cargador(conn, c.id)
    assert fichas.obtener_cargador(conn, c.id).activo is False
    assert c.id not in [x.id for x in fichas.listar_cargadores(conn)]
    assert c.id in [x.id for x in fichas.listar_cargadores(conn, solo_activos=False)]
    assert fichas.reactivar_cargador(conn, c.id).activo is True


def test_cargador_nif_unico(conn: sqlite3.Connection) -> None:
    fichas.crear_cargador(conn, razon_social="Uno", nif="A00000034", domicilio="X")
    with pytest.raises(fichas.DuplicadoError):
        fichas.crear_cargador(conn, razon_social="Dos", nif="a-00000034", domicilio="Y")
    otro = fichas.crear_cargador(conn, razon_social="Tres", nif="A00000042", domicilio="Z")
    with pytest.raises(fichas.DuplicadoError):
        fichas.actualizar_cargador(conn, otro.id, nif="A00000034")


def test_cargador_campos_obligatorios(conn: sqlite3.Connection) -> None:
    with pytest.raises(fichas.FichaError):
        fichas.crear_cargador(conn, razon_social="X", nif="", domicilio="Y")
    with pytest.raises(fichas.FichaError):
        fichas.crear_cargador(conn, razon_social="X", nif="A1", domicilio="  ")


def test_ficha_inexistente(conn: sqlite3.Connection) -> None:
    with pytest.raises(fichas.FichaNoEncontrada):
        fichas.obtener_cargador(conn, 999)
    with pytest.raises(fichas.FichaNoEncontrada):
        fichas.baja_vehiculo(conn, 999)


def test_vehiculo_alta_edicion_baja_y_unicidad(conn: sqlite3.Connection) -> None:
    v = fichas.crear_vehiculo(conn, matricula="1234-klm", tipo="tractora")
    assert v.matricula == "1234KLM"
    with pytest.raises(fichas.DuplicadoError):
        fichas.crear_vehiculo(conn, matricula="1234 KLM", tipo="rigido")
    with pytest.raises(fichas.FichaError):
        fichas.crear_vehiculo(conn, matricula="9999ZZZ", tipo="furgoneta")  # type: ignore[arg-type]
    v2 = fichas.actualizar_vehiculo(conn, v.id, autorizacion_especial="AEC-2026-77")
    assert v2.autorizacion_especial == "AEC-2026-77"
    assert fichas.actualizar_vehiculo(conn, v.id, autorizacion_especial="").autorizacion_especial is None
    assert fichas.obtener_vehiculo_por_matricula(conn, "1234 klm").id == v.id
    fichas.baja_vehiculo(conn, v.id)
    assert fichas.listar_vehiculos(conn) == []
    assert len(fichas.listar_vehiculos(conn, solo_activos=False)) == 1


@pytest.mark.parametrize("pin", ["123", "1234567890123", "abcd", "12a4", "²²²²", "١٢٣٤"])
def test_pin_solo_de_4_a_12_cifras_ascii(conn: sqlite3.Connection, pin: str) -> None:
    """«²» y las cifras arábigas son ``isdigit`` pero no se pueden teclear en el login (teclado numérico)."""
    with pytest.raises(fichas.FichaError, match="entre 4 y 12 cifras"):
        fichas.crear_usuario(conn, nombre="Pin", usuario="pin", pin=pin, rol="oficina")


def test_usuario_alta_pin_hasheado_edicion_baja(conn: sqlite3.Connection) -> None:
    u = fichas.crear_usuario(conn, nombre="Luis", usuario="Luis", pin="4321", rol="conductor")
    assert u.usuario == "luis" and u.rol == "conductor" and u.activo
    fila = conn.execute("SELECT pin_hash FROM usuarios WHERE id = ?", (u.id,)).fetchone()
    assert "4321" not in fila[0] and verify_pin("4321", fila[0])
    with pytest.raises(fichas.DuplicadoError):
        fichas.crear_usuario(conn, nombre="Otro", usuario="LUIS", pin="1111", rol="oficina")
    with pytest.raises(fichas.FichaError):
        fichas.crear_usuario(conn, nombre="Corto", usuario="c", pin="12", rol="oficina")
    with pytest.raises(fichas.FichaError):
        fichas.crear_usuario(conn, nombre="Rol", usuario="r", pin="1234", rol="jefe")  # type: ignore[arg-type]
    u2 = fichas.cambiar_pin(conn, u.id, "8888")
    assert verify_pin("8888", u2.pin_hash) and not verify_pin("4321", u2.pin_hash)
    assert fichas.actualizar_usuario(conn, u.id, nombre="Luis Pérez").nombre == "Luis Pérez"
    fichas.baja_usuario(conn, u.id)
    assert fichas.listar_usuarios(conn, rol="conductor") == []
    assert fichas.obtener_usuario_por_login(conn, "luis").activo is False


def test_migracion_v5_a_v6_sesion_version(tmp_path: Path) -> None:
    from conftest import sin_v6

    from deca.db import SCHEMA_PATH, connect, migrate

    s = Settings(_env_file=None, data_dir=tmp_path / "v5", secret_key="clave-de-pruebas-suficientemente-larga")
    c = connect(s)
    c.executescript(f"BEGIN;\n{sin_v6(SCHEMA_PATH.read_text(encoding='utf-8'))}\nPRAGMA user_version = 5;\nCOMMIT;")
    c.execute("INSERT INTO usuarios (nombre, usuario, pin_hash, rol, creado_en)"
              " VALUES ('Ana', 'ana', 'x', 'oficina', '2026-09-30T00:00:00Z')")
    migrate(c)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 12
    assert fichas.obtener_usuario_por_login(c, "ana").sesion_version == 0
    c.close()


def test_vehiculo_habitual_inexistente_es_error_de_ficha(conn: sqlite3.Connection) -> None:
    """Llega de un formulario: sin esto, la clave foránea daba un 500."""
    with pytest.raises(fichas.FichaError, match="no existe"):
        fichas.crear_usuario(conn, nombre="Luis", usuario="luis", pin="4321", rol="conductor", vehiculo_habitual_id=999)
    u = fichas.crear_usuario(conn, nombre="Luis", usuario="luis", pin="4321", rol="conductor")
    with pytest.raises(fichas.FichaError, match="no existe"):
        fichas.actualizar_usuario(conn, u.id, vehiculo_habitual_id=999)


@pytest.mark.parametrize("nif", [" - ", "..."])
def test_un_nif_que_solo_tiene_separadores_es_obligatorio(conn: sqlite3.Connection, nif: str) -> None:
    with pytest.raises(fichas.FichaError, match="obligatorio"):
        fichas.crear_cargador(conn, razon_social="Cargas Ejemplo S.L.", nif=nif, domicilio="Calle 1")


def test_una_matricula_que_solo_tiene_separadores_es_obligatoria(conn: sqlite3.Connection) -> None:
    with pytest.raises(fichas.FichaError, match="obligatorio"):
        fichas.crear_vehiculo(conn, matricula="---", tipo="tractora")


@pytest.mark.parametrize("nif", ["B00000001", "12345678A", "X0000000A", "A00000001"])
def test_cargador_con_nif_espanol_mal_escrito_no_se_guarda(conn: sqlite3.Connection, nif: str) -> None:
    """La letra o el dígito de control, como el NIF de la empresa en ``configurar`` (un dígito cambiado se colaba)."""
    with pytest.raises(fichas.FichaError, match="control"):
        fichas.crear_cargador(conn, razon_social="Piensos Ejemplo S.A.", nif=nif, domicilio="Calle Ejemplo 1, Vigo")


@pytest.mark.parametrize("nif", ["B00000026", "00000000T", "X0000000T", "PT500000000", "FR00000000000"])
def test_cargador_con_nif_valido_o_extranjero_se_guarda(conn: sqlite3.Connection, nif: str) -> None:
    c = fichas.crear_cargador(conn, razon_social="Piensos Ejemplo S.A.", nif=nif, domicilio="Calle Ejemplo 1, Vigo")
    assert c.nif == nif


def test_editar_cargador_tambien_comprueba_el_nif(conn: sqlite3.Connection) -> None:
    c = fichas.crear_cargador(conn, razon_social="Piensos Ejemplo S.A.", nif="B00000026", domicilio="Calle 1, Vigo")
    with pytest.raises(fichas.FichaError, match="control"):
        fichas.actualizar_cargador(conn, c.id, nif="B00000027")

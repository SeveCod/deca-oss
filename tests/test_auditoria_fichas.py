"""Los cambios de fichas que hace oficina (cargadores, vehículos, usuarios: altas, ediciones, bajas, PIN, enlace
del cargador, Telegram) quedan en la auditoría con quién, cuándo, antes y después, y sin ningún secreto."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.models import Cargador, Usuario
from deca.services import fichas


def _lineas(conn: sqlite3.Connection, accion: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM auditoria WHERE accion = ? ORDER BY id", (accion,)).fetchall()


def _ultima(conn: sqlite3.Connection, accion: str) -> tuple[sqlite3.Row, dict | None, dict | None]:
    filas = _lineas(conn, accion)
    assert filas, f"sin auditoría «{accion}»"
    f = filas[-1]
    return f, json.loads(f["antes_json"]) if f["antes_json"] else None, json.loads(f["despues_json"])


def test_editar_un_cargador_guarda_antes_y_despues_y_quien(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection,  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    r = c.post(f"/cargadores/{cargador.id}/editar",
               data={"razon_social": "Otra Razón S.L.", "nif": cargador.nif, "domicilio": cargador.domicilio})
    assert r.status_code == 303
    fila, antes, despues = _ultima(conn, "editar_cargadores")
    assert fila["usuario"] == "ana" and fila["deca_id"] is None
    assert antes is not None and antes["razon_social"] == cargador.razon_social
    assert despues is not None and despues["razon_social"] == "Otra Razón S.L." and despues["ficha"] == "cargadores"


def test_el_enlace_del_cargador_se_audita_sin_el_token(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection,  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    assert c.post(f"/cargadores/{cargador.id}/enlace").status_code == 303
    token = fichas.obtener_cargador(conn, cargador.id).enlace_token
    assert token
    fila, antes, despues = _ultima(conn, "renovar_enlace_cargadores")
    assert antes is not None and despues is not None
    assert antes["con_enlace"] is False and despues["con_enlace"] is True
    assert token not in (fila["antes_json"] or "") + fila["despues_json"]
    assert c.post(f"/cargadores/{cargador.id}/enlace/revocar").status_code == 303
    assert _ultima(conn, "revocar_enlace_cargadores")[2]["con_enlace"] is False  # type: ignore[index]


def test_usuarios_rol_pin_y_baja_se_auditan_sin_pin_ni_hash(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, usuario_oficina: Usuario,  # noqa: F811
) -> None:
    c = login("ana", "1234")
    assert c.post("/usuarios/nuevo", data={"nombre": "Persona Ejemplo", "usuario": "ejemplo", "rol": "conductor",
                                           "vehiculo_habitual_id": "", "pin": "482913"}).status_code == 303
    nuevo = fichas.obtener_usuario_por_login(conn, "ejemplo")
    assert nuevo is not None
    edicion = {"nombre": "Persona Ejemplo", "usuario": "ejemplo", "rol": "oficina", "vehiculo_habitual_id": ""}
    assert c.post(f"/usuarios/{nuevo.id}/editar", data=edicion).status_code == 303
    assert c.post(f"/usuarios/{nuevo.id}/pin", data={"pin": "605127"}).status_code == 303
    assert c.post(f"/usuarios/{nuevo.id}/baja").status_code == 303

    _, antes, despues = _ultima(conn, "editar_usuarios")
    assert (antes or {})["rol"] == "conductor" and (despues or {})["rol"] == "oficina"
    for accion in ("crear_usuarios", "editar_usuarios", "cambiar_pin_usuarios", "baja_usuarios"):
        assert len(_lineas(conn, accion)) == 1, accion
    hash_pin = fichas.obtener_usuario(conn, nuevo.id).pin_hash
    todo = " ".join((f["antes_json"] or "") + (f["despues_json"] or "")
                    for f in conn.execute("SELECT * FROM auditoria WHERE deca_id IS NULL"))
    assert "482913" not in todo and "605127" not in todo and hash_pin not in todo and "pin_hash" not in todo


def test_vehiculo_alta_y_edicion_se_auditan(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, usuario_oficina: Usuario,  # noqa: F811
) -> None:
    c = login("ana", "1234")
    campos = {"matricula": "0000AAA", "tipo": "rigido", "autorizacion_especial": "", "cargador_defecto_id": "",
              "destino_defecto": "", "semirremolque_defecto": "", "carga_util_max_kg": ""}
    assert c.post("/vehiculos/nuevo", data=campos).status_code == 303
    veh = fichas.obtener_vehiculo_por_matricula(conn, "0000AAA")
    assert veh is not None
    assert c.post(f"/vehiculos/{veh.id}/editar", data={**campos, "tipo": "tractora"}).status_code == 303
    _, antes, despues = _ultima(conn, "editar_vehiculos")
    assert (antes or {})["tipo"] == "rigido" and (despues or {})["tipo"] == "tractora"
    assert _ultima(conn, "crear_vehiculos")[1] is None


def test_un_cambio_que_falla_no_deja_auditoria(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, usuario_oficina: Usuario,  # noqa: F811
    cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    r = c.post(f"/cargadores/{cargador.id}/editar", data={"razon_social": "", "nif": "", "domicilio": ""})
    assert r.status_code == 422
    assert not _lineas(conn, "editar_cargadores")

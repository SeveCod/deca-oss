"""Redirecciones de error de ``routes_decas``: transiciones inválidas, no modificable y filtros de fecha."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.models import Deca, Usuario
from deca.services import decas

Login = Callable[[str, str], TestClient]


@pytest.fixture
def oficina(login: Login, usuario_oficina: Usuario) -> TestClient:  # noqa: F811
    return login("ana", "1234")


def _estado(conn: sqlite3.Connection, deca_id: int) -> str:
    return conn.execute("SELECT estado FROM decas WHERE id = ?", (deca_id,)).fetchone()[0]


@pytest.fixture
def llevar_a(
    conn: sqlite3.Connection, usuario_oficina: Usuario, entregar: Callable[[int], Deca]
) -> Callable[[Deca, str], Deca]:
    def _llevar_a(d: Deca, estado: str) -> Deca:
        if estado == "en_ruta":
            decas.marcar_en_ruta(conn, d.id, usuario_oficina)
        elif estado == "entregado":
            entregar(d.id)
        return decas.obtener(conn, d.id)[0]

    return _llevar_a


# ---------------------------------------------------------------- transiciones inválidas


@pytest.mark.parametrize("accion, estado_previo", [
    ("en-ruta", "en_ruta"),
    ("en-ruta", "entregado"),
])
def test_transicion_invalida_redirige_con_msg_y_no_cambia(
    oficina: TestClient, conn: sqlite3.Connection, llevar_a: Callable[[Deca, str], Deca],
    deca_generado: Callable[..., Deca], accion: str, estado_previo: str,
) -> None:
    d = llevar_a(deca_generado(), estado_previo)
    r = oficina.post(f"/decas/{d.id}/{accion}")
    assert (r.status_code, r.headers["location"]) == (303, f"/decas/{d.id}?msg=transicion")
    assert _estado(conn, d.id) == estado_previo


def test_en_ruta_valido_da_su_msg(
    oficina: TestClient, conn: sqlite3.Connection, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()
    assert oficina.post(f"/decas/{d.id}/en-ruta").headers["location"] == f"/decas/{d.id}?msg=en_ruta"
    assert _estado(conn, d.id) == "en_ruta"


def test_anular_estado_final_es_transicion_invalida(
    oficina: TestClient, conn: sqlite3.Connection, llevar_a: Callable[[Deca, str], Deca],
    deca_generado: Callable[..., Deca],
) -> None:
    d = llevar_a(deca_generado(), "entregado")
    r = oficina.post(f"/decas/{d.id}/anular", data={"motivo": "error"})
    assert r.headers["location"] == f"/decas/{d.id}?msg=transicion"
    assert _estado(conn, d.id) == "entregado"


def test_anular_dos_veces(oficina: TestClient, conn: sqlite3.Connection, deca_generado: Callable[..., Deca]) -> None:
    d = deca_generado()
    r = oficina.post(f"/decas/{d.id}/anular", data={"motivo": "duplicado"})
    assert r.headers["location"] == f"/decas/{d.id}?msg=anulado"
    r = oficina.post(f"/decas/{d.id}/anular", data={"motivo": "otra vez"})
    assert r.headers["location"] == f"/decas/{d.id}?msg=transicion"
    assert _estado(conn, d.id) == "anulado"


def test_anular_sin_motivo(oficina: TestClient, conn: sqlite3.Connection, deca_generado: Callable[..., Deca]) -> None:
    d = deca_generado()
    r = oficina.post(f"/decas/{d.id}/anular", data={"motivo": "   "})
    assert r.headers["location"] == f"/decas/{d.id}?msg=motivo"
    assert _estado(conn, d.id) == "generado"


def test_anular_conductor_403(
    login: Login, usuario_conductor: Usuario, deca_generado: Callable[..., Deca],  # noqa: F811
    conn: sqlite3.Connection,
) -> None:
    d = deca_generado(conductor_id=usuario_conductor.id)
    assert login("pablo", "5678").post(f"/decas/{d.id}/anular", data={"motivo": "x"}).status_code == 403
    assert _estado(conn, d.id) == "generado"


def test_transiciones_de_deca_inexistente_404(oficina: TestClient) -> None:
    for ruta in ("en-ruta", "anular"):
        assert oficina.post(f"/decas/9999/{ruta}", data={"motivo": "x"}).status_code == 404


# ---------------------------------------------------------------- modificar un DeCA no modificable


@pytest.mark.parametrize("estado", ["borrador", "entregado", "anulado"])
def test_modificar_no_modificable(
    oficina: TestClient, conn: sqlite3.Connection, usuario_oficina: Usuario, settings,  # type: ignore[no-untyped-def]
    hacer_form: Callable[..., object], deca_generado: Callable[..., Deca], estado: str,
    llevar_a: Callable[[Deca, str], Deca],
) -> None:
    if estado == "borrador":
        d = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    else:
        d = deca_generado()
        if estado == "entregado":
            d = llevar_a(d, "entregado")
        else:
            decas.anular(conn, settings, d.id, "prueba", usuario_oficina)
    esperado = f"/decas/{d.id}?msg=no_modificable"
    r = oficina.get(f"/decas/{d.id}/modificar")
    assert (r.status_code, r.headers["location"]) == (303, esperado)
    n = conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0]
    r = oficina.post(f"/decas/{d.id}/modificar", data={"motivo": "cambio", "fecha_transporte": "2026-10-06"})
    assert (r.status_code, r.headers["location"]) == (303, esperado)
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == n  # no nace versión nueva


def test_modificar_generado_si_es_modificable(
    oficina: TestClient, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()
    assert oficina.get(f"/decas/{d.id}/modificar").status_code == 200


# ---------------------------------------------------------------- filtros de fecha del listado


def test_filtro_fecha_invalida_avisa_y_se_ignora(
    oficina: TestClient, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()
    r = oficina.get("/decas?desde=no-es-fecha")
    assert r.status_code == 200
    assert "no es válida y se ha ignorado" in r.text
    assert d.numero in r.text  # el filtro roto no vacía el listado


def test_filtro_hasta_invalida_avisa(oficina: TestClient) -> None:
    assert "no es válida y se ha ignorado" in oficina.get("/decas?hasta=31-12-2026").text


def test_filtro_fechas_validas_sin_aviso_y_filtran(
    oficina: TestClient, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()  # fecha_transporte 2026-10-05
    r = oficina.get("/decas?desde=2026-10-05&hasta=2026-10-05")
    assert "no es válida" not in r.text and d.numero in r.text
    r = oficina.get("/decas?desde=2026-10-06")
    assert "no es válida" not in r.text and d.numero not in r.text
    r = oficina.get("/decas?hasta=2026-10-04")
    assert d.numero not in r.text


def test_filtro_una_valida_y_una_invalida(oficina: TestClient, deca_generado: Callable[..., Deca]) -> None:
    d = deca_generado()
    r = oficina.get("/decas?desde=2026-10-06&hasta=basura")
    assert "no es válida y se ha ignorado" in r.text
    assert d.numero not in r.text  # «desde» válido sí se aplica


def test_filtro_matricula_es_un_desplegable_con_la_flota_y_conserva_la_elegida(
    oficina: TestClient, conn: sqlite3.Connection, deca_generado: Callable[..., Deca]
) -> None:
    from deca.services import fichas

    fichas.crear_vehiculo(conn, matricula="8193DDD", tipo="rigido")
    fichas.crear_vehiculo(conn, matricula="R1111BBB", tipo="semirremolque")
    baja = fichas.crear_vehiculo(conn, matricula="7777ZZZ", tipo="tractora")
    conn.execute("UPDATE vehiculos SET activo = 0 WHERE id = ?", (baja.id,))
    d = deca_generado()
    html = oficina.get("/decas").text
    assert '<select name="matricula">' in html and 'name="matricula" value=' not in html
    assert '<optgroup label="Rígidos">' in html and '<optgroup label="Semirremolques">' in html
    assert "7777ZZZ" not in html  # una baja que ningún DeCA usó es un vehículo de prueba: no ensucia la lista
    assert '<option value="8193DDD" >8193DDD</option>' in html
    r = oficina.get("/decas?matricula=8193DDD")
    assert '<option value="8193DDD" selected>8193DDD</option>' in r.text
    assert d.numero not in r.text  # ese DeCA no es de esa matrícula: el filtro sigue funcionando


def test_filtro_matricula_conserva_una_baja_que_un_deca_uso(
    oficina: TestClient, conn: sqlite3.Connection, deca_generado: Callable[..., Deca]
) -> None:
    from deca.services import fichas

    d = deca_generado()
    v = conn.execute("SELECT id FROM vehiculos WHERE matricula = ?", (d.matricula_tractora,)).fetchone()
    v_id = v["id"] if v else fichas.crear_vehiculo(conn, matricula=d.matricula_tractora, tipo="tractora").id
    conn.execute("UPDATE vehiculos SET activo = 0 WHERE id = ?", (v_id,))
    assert f'<option value="{d.matricula_tractora}"' in oficina.get("/decas").text  # histórico filtrable

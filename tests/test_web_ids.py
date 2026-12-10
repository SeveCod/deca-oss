"""Identificadores tecleados o manipulados (cifras no ASCII como «²», enteros más allá de SQLite) no dan 500."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Cargador, DecaForm, Usuario
from deca.services import decas, fichas

Login = Callable[[str, str], TestClient]
ENORME = str(10**30)


@pytest.fixture
def oficina(login: Login, usuario_oficina: Usuario) -> TestClient:  # noqa: F811
    return login("ana", "1234")


@pytest.mark.parametrize("valor", ["²", ENORME])
def test_filtros_del_listado_con_ids_raros(oficina: TestClient, valor: str) -> None:
    assert oficina.get(f"/decas?cargador_id={valor}").status_code == 200
    assert oficina.get(f"/decas?limite={valor}").status_code == 200


@pytest.mark.parametrize("valor", ["²", ENORME])
def test_enlace_del_cargador_con_fichero_raro(
    client: TestClient, conn: sqlite3.Connection, cargador: Cargador, valor: str,  # noqa: F811
) -> None:
    token = fichas.renovar_enlace_cargador(conn, cargador.id)
    assert client.get(f"/c/{token}/{valor}.pdf").status_code == 404


@pytest.mark.parametrize("valor", ["²", ENORME])
def test_editar_borrador_con_ids_raros_repinta_el_formulario(
    oficina: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], cargador: Cargador, valor: str,
) -> None:
    d = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    datos = {"cargador_id": str(cargador.id), "fecha_transporte": "2026-12-10", "matricula_tractora": "0000AAA",
             "envio_origen": "A", "envio_destino": "B", "envio_naturaleza": "N", "envio_peso_kg": "100"}
    for campo in ("cargador_id", "ultima_foto", "conductor_id"):
        r = oficina.post(f"/decas/{d.id}/editar", data=datos | {campo: valor})
        assert r.status_code < 500, campo


def test_ids_de_ruta_enormes_son_404(oficina: TestClient) -> None:
    for ruta in (f"/decas/{ENORME}", f"/cargadores/{ENORME}/editar"):
        assert oficina.get(ruta).status_code == 404, ruta


@pytest.mark.parametrize("campo", ["cargador_id", "conductor_id"])
def test_editar_con_ficha_inexistente_repinta_el_formulario(
    oficina: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], cargador: Cargador, campo: str,
) -> None:
    d = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    datos = {"cargador_id": str(cargador.id), "fecha_transporte": "2026-12-10", "matricula_tractora": "0000AAA",
             "envio_origen": "A", "envio_destino": "B", "envio_naturaleza": "N", "envio_peso_kg": "100"}
    r = oficina.post(f"/decas/{d.id}/editar", data=datos | {campo: "999"})
    assert r.status_code == 422 and "elegido no existe" in r.text  # el formulario, no la página 404 genérica
    with pytest.raises(decas.ValidacionError):
        decas.crear_borrador(conn, hacer_form(**{campo: 999}), usuario_oficina, settings)


def test_limite_cero_del_listado_sigue_siendo_una_fila(
    oficina: TestClient, deca_generado: Callable[..., object],
) -> None:
    for _ in range(2):
        deca_generado()
    enlaces = [oficina.get(ruta).text.count('href="/decas/') for ruta in ("/decas?limite=0", "/decas")]
    assert enlaces[0] < enlaces[1]

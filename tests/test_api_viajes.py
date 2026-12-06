"""GET /api/viajes: exportación de viajes para un sistema de gestión externo (contrato deca-portes/1)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Deca, DecaForm, EnvioForm, Usuario
from deca.services import decas
from deca.web.app import create_app

TOKEN = "token-de-exportacion-de-pruebas"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OCTUBRE = {"desde": "2026-10-01", "hasta": "2026-10-31"}


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    s = settings.model_copy(update={"deca_export_token": TOKEN})
    with TestClient(create_app(s), base_url="https://testserver", follow_redirects=False) as c:
        yield c


def _viajes(api: TestClient, **params: str) -> dict[str, Any]:
    r = api.get("/api/viajes", params=params or OCTUBRE, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def _numeros(payload: dict[str, Any]) -> list[tuple[str, int, str]]:
    return [(d["numero"], d["version"], d["estado"]) for d in payload["decas"]]


def test_sin_token_configurado_no_existe(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="https://testserver") as c:
        assert c.get("/api/viajes", params=OCTUBRE, headers=AUTH).status_code == 404
        assert c.get("/api/viajes", params=OCTUBRE, headers={"Authorization": "Bearer "}).status_code == 404


@pytest.mark.parametrize("cabeceras", [
    {}, {"Authorization": "Bearer otro"}, {"Authorization": TOKEN}, {"Authorization": f"Basic {TOKEN}"},
    {"Authorization": f"Bearer {TOKEN} "},
])
def test_token_ausente_o_incorrecto_401(api: TestClient, cabeceras: dict[str, str]) -> None:
    r = api.get("/api/viajes", params=OCTUBRE, headers=cabeceras)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert "decas" not in r.json()


def test_el_token_se_comprueba_antes_que_las_fechas(api: TestClient) -> None:
    assert api.get("/api/viajes").status_code == 401


@pytest.mark.parametrize("params", [
    {}, {"desde": "2026-10-01"}, {"hasta": "2026-10-31"},
    {"desde": "2026-10-31", "hasta": "2026-10-01"},
    {"desde": "01/10/2026", "hasta": "2026-10-31"}, {"desde": "20261001", "hasta": "20261031"},
    {"desde": "2026-02-30", "hasta": "2026-03-01"},
])
def test_fechas_ausentes_o_invalidas_400(api: TestClient, params: dict[str, str]) -> None:
    assert api.get("/api/viajes", params=params, headers=AUTH).status_code == 400


def test_payload_del_contrato(
    api: TestClient, deca_generado: Callable[..., Deca], cargador: Any,
) -> None:
    d = deca_generado(envios=[
        EnvioForm(origen="Puerto de Vigo", destino="PIENOR 1 - Fontelo", naturaleza="Maíz",
                  peso_kg=12500.5, numero_albaran="A-1"),
        EnvioForm(origen="Puerto de Vigo", destino="Granxa Y - Vilafría", naturaleza="Soja",
                  magnitud_alternativa="2 contenedores", numero_albaran="A-2"),
    ])
    p = _viajes(api)
    assert p["contrato"] == "deca-portes/1"
    assert (p["desde"], p["hasta"]) == ("2026-10-01", "2026-10-31")
    assert p["generado_en"].endswith("Z") and len(p["generado_en"]) == 20
    assert p["decas"] == [{
        "numero": d.numero, "version": 1, "estado": "generado", "fecha_transporte": "2026-10-05",
        "matricula_tractora": d.matricula_tractora, "matricula_semirremolque": d.matricula_semirremolque,
        "cargador": cargador.razon_social, "cargador_nif": cargador.nif,
        "envios": [
            {"orden": 1, "origen": "Puerto de Vigo", "destino": "PIENOR 1 - Fontelo", "naturaleza": "Maíz",
             "peso_kg": 12500.5, "magnitud_alternativa": None, "numero_albaran": "A-1"},
            {"orden": 2, "origen": "Puerto de Vigo", "destino": "Granxa Y - Vilafría", "naturaleza": "Soja",
             "peso_kg": None, "magnitud_alternativa": "2 contenedores", "numero_albaran": "A-2"},
        ],
    }]


def test_borradores_fuera_incluso_anulados(
    api: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm],
) -> None:
    decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    decas.anular(conn, settings, b.id, "No sale", usuario_oficina)
    assert _viajes(api)["decas"] == []


def test_solo_la_ultima_version_con_su_estado_real(
    api: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    modificado = deca_generado()
    v2 = decas.modificar(conn, settings, modificado.id, hacer_form(matricula_semirremolque="R-1111-AAA"),
                         "Cambio de remolque", usuario_oficina)
    anulado = deca_generado()
    decas.anular(conn, settings, anulado.id, "Viaje cancelado", usuario_oficina)
    p = _viajes(api)
    assert _numeros(p) == sorted([(v2.numero, 2, "generado"), (anulado.numero, 1, "anulado")])
    vigente = next(d for d in p["decas"] if d["numero"] == v2.numero)
    assert vigente["matricula_semirremolque"] == v2.matricula_semirremolque != modificado.matricula_semirremolque


def test_fecha_filtrada_despues_de_la_ultima_version(
    api: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    """La v1 del 5-10 no se cuela en octubre si la v2 vigente pasó a noviembre."""
    v1 = deca_generado()
    decas.modificar(conn, settings, v1.id, hacer_form(fecha_transporte=date(2026, 11, 2)),
                    "Se aplaza", usuario_oficina)
    assert _viajes(api)["decas"] == []
    assert _numeros(_viajes(api, desde="2026-11-01", hasta="2026-11-30")) == [(v1.numero, 2, "generado")]


def test_rango_inclusivo_y_ordenado(api: TestClient, deca_generado: Callable[..., Deca]) -> None:
    fuera_antes = deca_generado(fecha_transporte=date(2026, 9, 30))
    ultimo = deca_generado(fecha_transporte=date(2026, 10, 31))
    primero = deca_generado(fecha_transporte=date(2026, 10, 1))
    fuera_despues = deca_generado(fecha_transporte=date(2026, 11, 1))
    p = _viajes(api)
    assert [d["numero"] for d in p["decas"]] == [primero.numero, ultimo.numero]
    assert fuera_antes.numero not in str(p) and fuera_despues.numero not in str(p)
    un_dia = _viajes(api, desde="2026-10-01", hasta="2026-10-01")
    assert [d["numero"] for d in un_dia["decas"]] == [primero.numero]


def test_no_cambia_nada(
    api: TestClient, conn: sqlite3.Connection, deca_generado: Callable[..., Deca],
) -> None:
    deca_generado()
    antes = [tuple(f) for f in conn.execute("SELECT * FROM decas")]
    auditoria = conn.execute("SELECT count(*) FROM auditoria").fetchone()[0]
    _viajes(api)
    assert [tuple(f) for f in conn.execute("SELECT * FROM decas")] == antes
    assert conn.execute("SELECT count(*) FROM auditoria").fetchone()[0] == auditoria

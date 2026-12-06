"""Semirremolque por defecto del vehículo (esquema v7): ficha, migración y precarga en el borrador."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from datetime import date
from pathlib import Path

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from test_defaults_vehiculo import ESQUEMA_V1

from deca.config import Settings
from deca.db import VERSION_ESQUEMA, migrate
from deca.models import Cargador, DecaForm, EnvioForm, Usuario, Vehiculo
from deca.services import decas, fichas

SEMI = "R7354FFF"


def _bbb(conn: sqlite3.Connection) -> Vehiculo:
    fichas.crear_vehiculo(conn, matricula=SEMI, tipo="semirremolque")
    return fichas.crear_vehiculo(conn, matricula="4521BBB", tipo="tractora", semirremolque_defecto="r-7354-fff")


def _input_semi(html: str) -> str:
    m = re.search(r'<input name="matricula_semirremolque"[^>]*>', html, re.DOTALL)
    assert m
    return m.group(0)


def test_migracion_anade_la_columna(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "v1.sqlite", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(ESQUEMA_V1)
    migrate(conn)
    assert VERSION_ESQUEMA >= 7
    assert "semirremolque_defecto" in {r[1] for r in conn.execute("PRAGMA table_info(vehiculos)")}
    veh = fichas.obtener_vehiculo_por_matricula(conn, "1111CCC")
    assert veh is not None and veh.semirremolque_defecto is None
    conn.close()


def test_ficha_normaliza_y_quita(conn: sqlite3.Connection) -> None:
    v = _bbb(conn)
    assert v.semirremolque_defecto == SEMI
    assert fichas.actualizar_vehiculo(conn, v.id, destino_defecto="Fontelo").semirremolque_defecto == SEMI
    assert fichas.actualizar_vehiculo(conn, v.id, semirremolque_defecto="").semirremolque_defecto is None


def test_borrador_manual_con_vehiculo_habitual_lleva_el_semi(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    cargador: Cargador,
) -> None:
    v = _bbb(conn)
    fichas.crear_usuario(conn, nombre="Marcos", usuario="marcos", pin="4444", rol="conductor",
                         vehiculo_habitual_id=v.id)
    c = login("marcos", "4444")
    r = c.post("/decas/nuevo/manual")
    assert r.status_code == 303
    deca_id = int(re.search(r"/decas/(\d+)", r.headers["location"]).group(1))  # type: ignore[union-attr]
    deca, _, _ = decas.obtener(conn, deca_id)
    assert deca.matricula_semirremolque == SEMI

    html = c.get(f"/decas/{deca_id}/editar").text
    campo = _input_semi(html)
    assert f'value="{SEMI}"' in campo and 'data-confianza="regla"' in campo and "data-regla-semi" in campo
    assert 'class="pequeno nota-regla" data-nota-regla="semirremolque"' in html
    assert f'<option value="4521BBB" data-semirremolque-defecto="{SEMI}">' in html
    # Sin campo de autorización especial (decisión del propietario 2026-10-05): el PDF pone «No aplica»
    assert 'name="autorizacion_especial"' not in html


def test_get_editar_rellena_vacio_y_respeta_el_elegido(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, settings: Settings, cargador: Cargador,
) -> None:
    _bbb(conn)
    form = DecaForm(cargador_id=cargador.id, fecha_transporte=date(2026, 10, 5), matricula_tractora="4521BBB",
                    envios=[EnvioForm(origen="A Coruña", naturaleza="Soja")])
    vacio = decas.crear_borrador(conn, form, usuario_oficina, settings)
    otro = decas.crear_borrador(conn, form.model_copy(update={"matricula_semirremolque": "R1111AAA"}),
                                usuario_oficina, settings)
    c = login("ana", "1234")
    assert f'value="{SEMI}"' in _input_semi(c.get(f"/decas/{vacio.id}/editar").text)
    campo = _input_semi(c.get(f"/decas/{otro.id}/editar").text)
    assert 'value="R1111AAA"' in campo and 'data-confianza="regla"' not in campo


def test_ficha_vehiculo_por_web(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario,
) -> None:
    c = login("ana", "1234")
    assert 'name="semirremolque_defecto"' in c.get("/vehiculos/nuevo").text
    r = c.post("/vehiculos/nuevo", data={"matricula": "4521BBB", "tipo": "tractora", "autorizacion_especial": "",
                                         "cargador_defecto_id": "", "destino_defecto": "",
                                         "semirremolque_defecto": "R 7354 FFF"})
    assert r.status_code == 303
    veh = fichas.obtener_vehiculo_por_matricula(conn, "4521BBB")
    assert veh is not None and veh.semirremolque_defecto == SEMI
    assert SEMI in c.get("/vehiculos").text


def test_estaticos_con_huella_en_la_url(client: TestClient) -> None:  # noqa: F811
    """Cloudflare cachea /static/ 4 h: la URL cambia con el contenido para que el deploy llegue."""
    html = client.get("/login").text
    assert re.search(r'<script src="/static/app\.js\?v=[0-9a-f]{10}" defer>', html)
    assert re.search(r'href="/static/app\.css\?v=[0-9a-f]{10}"', html)

"""Carga útil máxima por vehículo (esquema v11): aviso de peso por línea y por la suma del DeCA con el límite de la
tractora o, si su ficha no lo tiene, el general (``PESO_MAX_CARGA_KG``). Solo marcan: nunca cambian un valor."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.db import SCHEMA_PATH, connect, migrate
from deca.models import Cargador, Usuario
from deca.services import coherencia, fichas

GLOBAL_KG = 18000.0


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Respaldo global distinto de los 20 000 de CCC/DDD para saber qué límite se aplicó."""
    return settings.model_copy(update={"peso_max_carga_kg": GLOBAL_KG})


@pytest.fixture
def flota(conn: sqlite3.Connection) -> None:
    for matricula, kg in (("CCC", "20000"), ("DDD", "20.000"), ("BBB", "33000"), ("9999ZZZ", "")):
        fichas.crear_vehiculo(conn, matricula=matricula, tipo="tractora", carga_util_max_kg=kg)


# ---------------------------------------------------------------- reglas puras


def test_aviso_suma_solo_con_dos_lineas_y_dice_las_que_no_cuentan() -> None:
    doce = {"peso_kg": "12000", "magnitud_alternativa": ""}
    assert coherencia.aviso_suma([doce], 20000) is None  # con una línea ya avisa la línea
    assert coherencia.aviso_suma([doce, doce], None) is None  # sin límite, sin aviso
    assert coherencia.aviso_suma([doce, {"peso_kg": "8000", "magnitud_alternativa": ""}], 20000) is None
    aviso = coherencia.aviso_suma([doce, doce, {"peso_kg": "", "magnitud_alternativa": "2 contenedores"}], 20000)
    assert aviso == ("La suma de los envíos, 24000 kg, supera 20000 kg de carga útil: compruébalo"
                     " (no cuenta 1 línea en otra magnitud)")
    # Una línea en otra magnitud no suma aunque lleve un peso escrito
    assert coherencia.aviso_suma([doce, {"peso_kg": "12000", "magnitud_alternativa": "1 contenedor"}], 20000) is None


def test_aviso_peso_no_mira_otra_magnitud() -> None:
    assert coherencia.aviso_peso({"peso_kg": "25000", "magnitud_alternativa": "2 contenedores"}, 20000) is None
    assert "supera 20000 kg" in (coherencia.aviso_peso({"peso_kg": "25.000"}, 20000) or "")


# ---------------------------------------------------------------- formulario (los cuatro casos pedidos)


def _formulario(c: TestClient, cargador: Cargador, conductor: Usuario, tractora: str,
                pesos: list[str]) -> str:
    editar = c.post("/decas/nuevo/manual").headers["location"]
    n = len(pesos)
    datos = {"conductor_id": str(conductor.id), "cargador_id": str(cargador.id), "fecha_transporte": "2026-10-05",
             "matricula_tractora": tractora, "matricula_semirremolque": "", "autorizacion_especial": "",
             "observaciones": "", "envio_origen": ["Vigo"] * n, "envio_destino": ["Castrolán"] * n,
             "envio_naturaleza": ["Maíz"] * n, "envio_peso_kg": pesos, "envio_magnitud_alternativa": [""] * n,
             "envio_foto_id": [""] * n, "envio_numero_albaran": [""] * n, "envio_hora_carga": [""] * n}
    assert c.post(editar, data=datos).status_code == 303
    return c.get(editar).text


def _pesos(html: str) -> list[str]:
    return re.findall(r'<input name="envio_peso_kg"[^>]*>', html)


def _suma(html: str) -> str:
    m = re.search(r'<p class="aviso-campo( oculto)?" data-suma-carga role="status">([^<]*)</p>', html)
    assert m
    return m.group(2)


@pytest.fixture
def entrar(login: Callable[[str, str], TestClient], usuario_oficina: Usuario, flota: None,  # noqa: F811
           conductor_asignado: Usuario) -> TestClient:
    return login("ana", "1234")


def test_bbb_con_30000_sin_aviso(entrar: TestClient, cargador: Cargador, conductor_asignado: Usuario) -> None:
    html = _formulario(entrar, cargador, conductor_asignado, "BBB", ["30000"])
    [peso] = _pesos(html)
    assert "data-aviso" not in peso and 'value="30000' in peso  # 33 000 de BBB, no los 18 000 generales
    assert _suma(html) == ""


def test_ccc_con_25000_avisa_sin_cambiar_el_valor(
    entrar: TestClient, cargador: Cargador, conductor_asignado: Usuario,
) -> None:
    html = _formulario(entrar, cargador, conductor_asignado, "CCC", ["25000"])
    [peso] = _pesos(html)
    assert "data-aviso" in peso and 'value="25000' in peso
    assert "supera 20000 kg de carga útil" in html


def test_dos_lineas_de_12000_en_ddd_avisan_por_la_suma(
    entrar: TestClient, cargador: Cargador, conductor_asignado: Usuario,
) -> None:
    html = _formulario(entrar, cargador, conductor_asignado, "DDD", ["12000", "12000"])
    assert all("data-aviso" not in p for p in _pesos(html))  # cada línea cabe
    assert _suma(html) == "La suma de los envíos, 24000 kg, supera 20000 kg de carga útil: compruébalo"


def test_tractora_sin_carga_util_usa_el_respaldo_global(
    entrar: TestClient, cargador: Cargador, conductor_asignado: Usuario,
) -> None:
    html = _formulario(entrar, cargador, conductor_asignado, "9999 ZZZ", ["19000"])
    [peso] = _pesos(html)
    assert "data-aviso" in peso and "supera 18000 kg de carga útil" in html
    # Tractora que ni siquiera tiene ficha: también el general
    html = _formulario(entrar, cargador, conductor_asignado, "0000AAA", ["19000"])
    assert "supera 18000 kg de carga útil" in html


def test_sin_carga_util_ni_general_no_hay_aviso_de_maximo(
    login: Callable[[str, str], TestClient], usuario_oficina: Usuario, flota: None,  # noqa: F811
    cargador: Cargador, conductor_asignado: Usuario, conn: sqlite3.Connection, settings: Settings,
) -> None:
    from deca.web.app import create_app

    sin_general = settings.model_copy(update={"peso_max_carga_kg": None})
    with TestClient(create_app(sin_general), base_url="https://testserver", follow_redirects=False) as c:
        assert c.post("/login", data={"usuario": "ana", "pin": "1234"}).status_code == 303
        html = _formulario(c, cargador, conductor_asignado, "9999ZZZ", ["50000"])
    assert "data-aviso" not in _pesos(html)[0]


# ---------------------------------------------------------------- cambio de tractora en el formulario (app.js)


def test_avisos_peso_recalcula_con_la_tractora_nueva(entrar: TestClient) -> None:
    def pedir(tractora: str, pesos: list[str], magnitudes: list[str]) -> dict[str, object]:
        r = entrar.get("/decas/avisos-peso", params={"tractora": tractora, "peso": pesos, "magnitud": magnitudes})
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        return r.json()

    assert pedir("BBB", ["25000"], [""]) == {"lineas": [None], "suma": None}
    ccc = pedir("ccc", ["25000"], [""])
    assert "supera 20000 kg" in str(ccc["lineas"][0]) and ccc["suma"] is None
    ddd = pedir("DDD", ["12000", "12000", ""], ["", "", "2 contenedores"])
    assert ddd["lineas"] == [None, None, None]
    assert "24000 kg, supera 20000" in str(ddd["suma"]) and "1 línea en otra magnitud" in str(ddd["suma"])
    assert "supera 18000" in str(pedir("9999ZZZ", ["19000"], [""])["lineas"][0])


def test_avisos_peso_pide_sesion(client: TestClient) -> None:  # noqa: F811
    assert client.get("/decas/avisos-peso", params={"tractora": "CCC"}).status_code in (303, 401)


# ---------------------------------------------------------------- ficha del vehículo y migración


def test_ficha_del_vehiculo_edita_y_quita_la_carga_util(
    login: Callable[[str, str], TestClient], usuario_oficina: Usuario, conn: sqlite3.Connection,  # noqa: F811
) -> None:
    c = login("ana", "1234")
    base = {"matricula": "CCC", "tipo": "tractora", "autorizacion_especial": "", "cargador_defecto_id": "",
            "destino_defecto": "", "semirremolque_defecto": ""}
    assert c.post("/vehiculos/nuevo", data=base | {"carga_util_max_kg": "20.000"}).status_code == 303
    veh = fichas.obtener_vehiculo_por_matricula(conn, "CCC")
    assert veh is not None and veh.carga_util_max_kg == 20000.0
    assert 'name="carga_util_max_kg" type="text" value="20000"' in c.get(f"/vehiculos/{veh.id}/editar").text
    r = c.post(f"/vehiculos/{veh.id}/editar", data=base | {"carga_util_max_kg": "mucho"})
    assert r.status_code == 422 and "debe ser un número" in r.text
    assert c.post(f"/vehiculos/{veh.id}/editar", data=base | {"carga_util_max_kg": ""}).status_code == 303
    assert fichas.obtener_vehiculo(conn, veh.id).carga_util_max_kg is None


V11 = (",\n  -- v11: carga útil máxima en kg (aviso de peso al revisar; NULL = la general, PESO_MAX_CARGA_KG)\n"
       "  carga_util_max_kg REAL);")


def _bd_v10(tmp_path: Path, matriculas: list[str]) -> sqlite3.Connection:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    assert V11 in sql
    s = Settings(_env_file=None, data_dir=tmp_path / "v10", secret_key="clave-de-pruebas-suficientemente-larga")
    c = connect(s)
    c.executescript(f"BEGIN;\n{sql.replace(V11, ');')}\nPRAGMA user_version = 10;\nCOMMIT;")
    for m in matriculas:
        c.execute("INSERT INTO vehiculos (matricula, tipo, creado_en) VALUES (?, 'tractora', '2026-10-01T00:00:00Z')",
                  (m,))
    return c


def test_migracion_v10_a_v11_solo_anade_la_columna_y_deja_null(tmp_path: Path) -> None:
    """Solo esquema: la carga útil de cada vehículo se pone en su ficha, nunca la rellena la migración."""
    c = _bd_v10(tmp_path, ["1111BBB", "2222CCC"])
    migrate(c)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 12
    cargas = dict(c.execute("SELECT matricula, carga_util_max_kg FROM vehiculos").fetchall())
    assert cargas == {"1111BBB": None, "2222CCC": None}
    migrate(c)  # idempotente
    c.close()

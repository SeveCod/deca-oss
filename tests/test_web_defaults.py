"""Regla del vehículo en la web: precarga de cargador y destino al crear el borrador (manual y foto),
en ``GET /decas/{id}/editar``, datalist con los ``data-*`` para el cliente y fichas de vehículo."""

from __future__ import annotations

import io
import json
import re
import sqlite3
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx
import pytest
import respx
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from PIL import Image

from deca.config import Settings
from deca.models import Cargador, DecaForm, EnvioForm, Usuario, Vehiculo
from deca.services import decas, fichas

URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"
DESTINO_PIENOR = "PIENOR, Outeiro s/n, 36999 Fontelo (Pontevedra)"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={
        "openrouter_api_key": "sk-or-prueba",
        "openrouter_base_url": "https://openrouter.test/api/v1",
    })


@pytest.fixture
def pienor(conn: sqlite3.Connection, cargador: Cargador) -> Cargador:
    """PIENOR va después de «Conservas del Atlántico» (fixture ``cargador``), que es el primer activo."""
    return fichas.crear_cargador(conn, razon_social="Piensos del Norte S.A.", nif="A36999999",
                                 domicilio="Outeiro s/n, 36999 Fontelo (Pontevedra)")


@pytest.fixture
def ccc(conn: sqlite3.Connection, pienor: Cargador) -> Vehiculo:
    return fichas.crear_vehiculo(conn, matricula="1111CCC", tipo="tractora", cargador_defecto_id=pienor.id)


@pytest.fixture
def bbb(conn: sqlite3.Connection) -> Vehiculo:
    return fichas.crear_vehiculo(conn, matricula="2222BBB", tipo="tractora", destino_defecto=DESTINO_PIENOR)


def _conductor(conn: sqlite3.Connection, login: Callable[[str, str], TestClient], vehiculo: Vehiculo) -> TestClient:  # noqa: F811
    fichas.crear_usuario(conn, nombre="José M.", usuario="lucia", pin="4444", rol="conductor",
                         vehiculo_habitual_id=vehiculo.id)
    return login("lucia", "4444")


def _id_de(location: str) -> int:
    m = re.search(r"/decas/(\d+)", location)
    assert m, location
    return int(m.group(1))


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(buf, format="JPEG")
    return buf.getvalue()


def _respuesta_modelo() -> dict[str, Any]:
    campos = {
        "origen": {"valor": "Puerto de Vigo, terminal de Guixar", "confianza": "alta"},
        "destino": {"valor": "Polígono A Granxa, O Porriño", "confianza": "alta"},
        "naturaleza": {"valor": "Soja a granel", "confianza": "alta"},
        "peso_kg": {"valor": "24500", "confianza": "media"},
        "cargador_texto": {"valor": "CONSERVAS DEL ATLANTICO, SA", "confianza": "media"},
        "fecha": {"valor": None, "confianza": "baja"},
        "notas": None,
    }
    return {"choices": [{"message": {"content": json.dumps(campos)}}], "usage": {"total_tokens": 900}}


def _seleccionado(html: str) -> str | None:
    m = re.search(r'<select name="cargador_id".*?</select>', html, re.DOTALL)
    assert m
    sel = re.search(r'<option value="(\d*)"\s+selected', m.group(0))
    return sel.group(1) if sel else None


def test_manual_con_vehiculo_ccc_preselecciona_pienor(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    cargador: Cargador, pienor: Cargador, ccc: Vehiculo,
) -> None:
    c = _conductor(conn, login, ccc)
    r = c.post("/decas/nuevo/manual")
    assert r.status_code == 303
    deca_id = _id_de(r.headers["location"])
    deca, _, _ = decas.obtener(conn, deca_id)
    assert deca.cargador_id == pienor.id and deca.matricula_tractora == "1111CCC"

    html = c.get(f"/decas/{deca_id}/editar").text
    assert _seleccionado(html) == str(pienor.id)
    assert re.search(r'<select name="cargador_id"[^>]*data-confianza="regla"', html, re.DOTALL)
    assert f'data-regla-valor="{pienor.id}"' in html
    assert 'class="pequeno nota-regla" data-nota-regla="cargador"' in html  # nota visible
    assert "conf-regla" in html


def test_foto_con_vehiculo_bbb_no_pisa_el_destino_leido(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    cargador: Cargador, pienor: Cargador, bbb: Vehiculo,
) -> None:
    # Decisión del propietario (2026-10-05): la regla del vehículo nunca pisa el destino leído
    c = _conductor(conn, login, bbb)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(200, json=_respuesta_modelo()))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", _jpeg(), "image/jpeg"))])
    assert r.status_code == 303
    deca_id = _id_de(r.headers["location"])
    _, envios, _ = decas.obtener(conn, deca_id)
    assert envios[0].destino == "Polígono A Granxa, O Porriño"

    html = c.get(f"/decas/{deca_id}/editar").text
    m = re.search(r'<input name="envio_destino"[^>]*>', html, re.DOTALL)
    assert m and 'value="Polígono A Granxa, O Porriño"' in m.group(0) and 'data-confianza="alta"' in m.group(0)
    assert 'class="pequeno nota-regla oculto" data-nota-regla="destino"' in html


def test_destino_leido_igual_al_de_la_regla_no_se_marca_como_regla(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    cargador: Cargador, pienor: Cargador, bbb: Vehiculo,
) -> None:
    # Si la foto lee justo el destino por defecto, sigue siendo un dato leído: el cliente no debe vaciarlo
    # ni sustituirlo al cambiar de tractora (no lleva data-regla-valor)
    respuesta = _respuesta_modelo()
    campos = json.loads(respuesta["choices"][0]["message"]["content"])
    campos["destino"] = {"valor": DESTINO_PIENOR, "confianza": "alta"}
    respuesta["choices"][0]["message"]["content"] = json.dumps(campos)
    c = _conductor(conn, login, bbb)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(200, json=respuesta))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", _jpeg(), "image/jpeg"))])
    deca_id = _id_de(r.headers["location"])
    html = c.get(f"/decas/{deca_id}/editar").text
    m = re.search(r'<input name="envio_destino"[^>]*>', html, re.DOTALL)
    assert m and f'value="{DESTINO_PIENOR}"' in m.group(0)
    assert "data-regla-valor" not in m.group(0) and 'data-confianza="alta"' in m.group(0)
    assert 'class="pequeno nota-regla oculto" data-nota-regla="destino"' in html


def test_foto_con_vehiculo_bbb_sin_destino_leido_lleva_el_de_la_regla(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    cargador: Cargador, pienor: Cargador, bbb: Vehiculo,
) -> None:
    respuesta = _respuesta_modelo()
    campos = json.loads(respuesta["choices"][0]["message"]["content"])
    campos["destino"] = {"valor": None, "confianza": "baja"}
    respuesta["choices"][0]["message"]["content"] = json.dumps(campos)
    c = _conductor(conn, login, bbb)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(200, json=respuesta))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", _jpeg(), "image/jpeg"))])
    assert r.status_code == 303
    deca_id = _id_de(r.headers["location"])
    _, envios, _ = decas.obtener(conn, deca_id)
    assert envios[0].destino == DESTINO_PIENOR and envios[0].origen == "Puerto de Vigo, terminal de Guixar"

    html = c.get(f"/decas/{deca_id}/editar").text
    m = re.search(r'<input name="envio_destino"[^>]*>', html, re.DOTALL)
    assert m and 'data-confianza="regla"' in m.group(0)
    assert 'value="PIENOR, Outeiro s/n, 36999 Fontelo (Pontevedra)"' in m.group(0)
    # BBB no tiene cargador por defecto: manda la sugerencia de la foto
    assert _seleccionado(html) == str(cargador.id)
    assert 'class="pequeno nota-regla oculto" data-nota-regla="cargador"' in html


def test_get_editar_aplica_regla_segun_tractora_sin_pisar_eleccion(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, settings: Settings, cargador: Cargador, pienor: Cargador, ccc: Vehiculo,
    bbb: Vehiculo,
) -> None:
    # Borrador de oficina (sin vehículo habitual) con tractora CCC y el cargador provisional
    form = DecaForm(cargador_id=cargador.id, fecha_transporte=date(2026, 10, 5), matricula_tractora="1111 ccc",
                    envios=[EnvioForm(origen="Vigo", naturaleza="Soja")])
    b = decas.crear_borrador(conn, form, usuario_oficina, settings)
    c = login("ana", "1234")
    html = c.get(f"/decas/{b.id}/editar").text
    assert _seleccionado(html) == str(pienor.id)

    # La persona elige otro cargador y guarda: la regla ya no lo pisa
    datos = {"cargador_id": str(cargador.id), "fecha_transporte": "2026-10-05", "matricula_tractora": "1111CCC",
             "envio_origen": ["Vigo"], "envio_destino": [""], "envio_naturaleza": ["Soja"],
             "envio_peso_kg": ["1000"], "envio_magnitud_alternativa": [""], "envio_foto_id": [""]}
    assert c.post(f"/decas/{b.id}/editar", data=datos).status_code == 303
    html = c.get(f"/decas/{b.id}/editar").text
    assert _seleccionado(html) == str(cargador.id)
    assert not re.search(r'<select name="cargador_id"[^>]*data-confianza="regla"', html, re.DOTALL)

    # Cambia a BBB con destino vacío: GET editar lo rellena con la regla
    datos["matricula_tractora"] = "2222BBB"
    assert c.post(f"/decas/{b.id}/editar", data=datos).status_code == 303
    html = c.get(f"/decas/{b.id}/editar").text
    m = re.search(r'<input name="envio_destino"[^>]*>', html, re.DOTALL)
    assert m and DESTINO_PIENOR in m.group(0) and 'data-confianza="regla"' in m.group(0)
    assert _seleccionado(html) == str(cargador.id)


def test_datalist_lleva_los_data_de_la_regla(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    cargador: Cargador, pienor: Cargador, ccc: Vehiculo, bbb: Vehiculo,
) -> None:
    c = _conductor(conn, login, ccc)
    deca_id = _id_de(c.post("/decas/nuevo/manual").headers["location"])
    html = c.get(f"/decas/{deca_id}/editar").text
    m = re.search(r'<datalist id="lista-tractoras">(.*?)</datalist>', html, re.DOTALL)
    assert m
    lista = m.group(1)
    assert f'<option value="1111CCC" data-cargador-defecto="{pienor.id}">' in lista
    assert f'<option value="2222BBB" data-destino-defecto="{DESTINO_PIENOR}">' in lista
    assert "data-regla-origen" in html and "data-regla-cargador" in html


def test_ficha_vehiculo_con_defaults_por_web(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador, pienor: Cargador,
) -> None:
    c = login("ana", "1234")
    r = c.get("/vehiculos/nuevo")
    assert 'name="cargador_defecto_id"' in r.text and 'name="destino_defecto"' in r.text
    assert "Piensos del Norte S.A." in r.text

    r = c.post("/vehiculos/nuevo", data={"matricula": "5555 DDD", "tipo": "tractora", "autorizacion_especial": "",
                                         "cargador_defecto_id": str(pienor.id), "destino_defecto": ""})
    assert r.status_code == 303
    veh = fichas.obtener_vehiculo_por_matricula(conn, "5555DDD")
    assert veh is not None and veh.cargador_defecto_id == pienor.id

    r = c.post(f"/vehiculos/{veh.id}/editar", data={"matricula": "5555DDD", "tipo": "tractora",
                                                    "autorizacion_especial": "", "cargador_defecto_id": "",
                                                    "destino_defecto": DESTINO_PIENOR})
    assert r.status_code == 303
    veh = fichas.obtener_vehiculo(conn, veh.id)
    assert veh.cargador_defecto_id is None and veh.destino_defecto == DESTINO_PIENOR

    fichas.actualizar_vehiculo(conn, veh.id, cargador_defecto_id=pienor.id)
    listado = c.get("/vehiculos").text
    assert "Cargador por defecto" in listado and "Piensos del Norte S.A." in listado and DESTINO_PIENOR in listado

    r = c.post("/vehiculos/nuevo", data={"matricula": "6666XXX", "tipo": "tractora", "autorizacion_especial": "",
                                         "cargador_defecto_id": "999", "destino_defecto": ""})
    assert r.status_code == 422 and "no existe" in r.text

"""Flujo completo por HTTP: login, foto con OpenRouter mockeado (respx), revisión, generar, conductor,
PDF público, transiciones, errores de validación, modificar y fallo de la lectura."""

from __future__ import annotations

import io
import json
import re
import sqlite3
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from PIL import Image

from deca.config import Settings
from deca.models import Cargador, Deca, Usuario, Vehiculo
from deca.services import decas
from deca.tiempo import ahora_utc, iso_utc
from deca.web.routes_decas import hoy_madrid

URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Los ajustes de dominio más una clave de OpenRouter falsa (la red la intercepta respx)."""
    return settings.model_copy(update={
        "openrouter_api_key": "sk-or-prueba",
        "openrouter_base_url": "https://openrouter.test/api/v1",
    })


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(buf, format="JPEG")
    return buf.getvalue()


def _respuesta_modelo(fecha: str) -> dict[str, Any]:
    campos = {
        "origen": {"valor": "Puerto de Vigo, terminal de Guixar", "confianza": "alta"},
        "destino": {"valor": "Polígono A Granxa, O Porriño", "confianza": "media"},
        "naturaleza": {"valor": "Bobinas de acero", "confianza": "alta"},
        "peso_kg": {"valor": "24500", "confianza": "baja"},
        "cargador_texto": {"valor": "CONSERVAS DEL ATLANTICO, SA", "confianza": "media"},
        "fecha": {"valor": fecha, "confianza": "alta"},
        "notas": None,
    }
    return {"choices": [{"message": {"content": json.dumps(campos)}}], "usage": {"total_tokens": 900}}


def _form(cargador_id: int | str, fecha: str, **extra: Any) -> dict[str, Any]:
    datos: dict[str, Any] = {
        "cargador_id": str(cargador_id),
        "fecha_transporte": fecha,
        "matricula_tractora": "1234KLM",
        "matricula_semirremolque": "R9876BCD",
        "autorizacion_especial": "",
        "observaciones": "",
        "envio_origen": ["Puerto de Vigo, terminal de Guixar"],
        "envio_destino": ["Polígono A Granxa, O Porriño"],
        "envio_naturaleza": ["Bobinas de acero"],
        "envio_peso_kg": ["24500"],
        "envio_magnitud_alternativa": [""],
        "envio_foto_id": [""],
    }
    datos.update(extra)
    return datos


def _id_de(location: str) -> int:
    m = re.search(r"/decas/(\d+)", location)
    assert m, location
    return int(m.group(1))


# ---------------------------------------------------------------- acceso


def test_login_ko_y_ok(client: TestClient, usuario_oficina: Usuario) -> None:  # noqa: F811
    r = client.post("/login", data={"usuario": "ana", "pin": "0000"})
    assert r.status_code == 401
    assert "Usuario o PIN incorrectos" in r.text
    assert "deca_sesion" not in r.headers.get("set-cookie", "")

    r = client.post("/login", data={"usuario": "ana", "pin": "1234", "next": "/cargadores"})
    assert r.status_code == 303 and r.headers["location"] == "/cargadores"
    cookie = r.headers["set-cookie"].lower()
    assert "deca_sesion=" in cookie and "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/cargadores").status_code == 200


def test_sin_sesion_redirige_a_login(client: TestClient) -> None:  # noqa: F811
    r = client.get("/decas?estado=generado")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login?next=%2Fdecas%3Festado%3Dgenerado")


def test_login_no_redirige_fuera(client: TestClient, usuario_oficina: Usuario) -> None:  # noqa: F811
    r = client.post("/login", data={"usuario": "ana", "pin": "1234", "next": "//malo.example"})
    assert r.headers["location"] == "/decas"


def test_conductor_bloqueado_en_fichas(login: Callable[[str, str], TestClient], usuario_conductor: Usuario) -> None:  # noqa: F811
    c = login("pablo", "5678")
    for ruta in ("/cargadores", "/vehiculos", "/usuarios"):
        assert c.get(ruta).status_code == 403
    assert c.post("/cargadores/nuevo", data={"razon_social": "X"}).status_code == 403


def test_conductor_no_ve_deca_ajeno(
    login: Callable[[str, str], TestClient], usuario_conductor: Usuario,  # noqa: F811
    deca_generado: Callable[..., Deca],
) -> None:
    d = deca_generado()  # creado por oficina, sin conductor asignado
    c = login("pablo", "5678")
    assert c.get(f"/decas/{d.id}").status_code == 404
    assert c.post(f"/decas/{d.id}/en-ruta").status_code == 404


# ---------------------------------------------------------------- flujo completo


def test_flujo_completo_conductor_con_foto(
    login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_conductor: Usuario, cargador: Cargador, vehiculo: Vehiculo,
) -> None:
    hoy = hoy_madrid(settings).isoformat()
    c = login("pablo", "5678")

    with respx.mock(assert_all_called=True) as mock:
        ruta = mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(200, json=_respuesta_modelo(hoy)))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", _jpeg(), "image/jpeg"))])
    assert ruta.call_count == 1
    assert r.status_code == 303 and r.headers["location"].endswith("/editar")
    deca_id = _id_de(r.headers["location"])
    fotos = list(settings.fotos_dir.rglob("*.jpg"))
    assert len(fotos) == 1 and re.fullmatch(r"[0-9a-f]{64}\.jpg", fotos[0].name)

    r = c.get(f"/decas/{deca_id}/editar")
    assert r.status_code == 200
    assert 'value="Puerto de Vigo, terminal de Guixar"' in r.text
    assert 'value="Bobinas de acero"' in r.text
    assert 'value="24500"' in r.text
    assert f'value="{hoy}"' in r.text
    assert re.search(rf'<option value="{cargador.id}"\s+selected', r.text)
    assert 'data-confianza="alta"' in r.text and 'data-confianza="baja"' in r.text

    r = c.post(f"/decas/{deca_id}/editar", data=_form(cargador.id, hoy))
    assert r.status_code == 303 and "msg=guardado" in r.headers["location"]

    r = c.post(f"/decas/{deca_id}/generar", data=_form(cargador.id, hoy))
    assert r.status_code == 303 and r.headers["location"].startswith(f"/decas/{deca_id}")

    r = c.get(f"/decas/{deca_id}")
    assert r.status_code == 200
    m = re.search(r'/d/([0-9a-f-]{36})\.pdf', r.text)
    assert m and "/qr/" in r.text
    uid = m.group(1)

    r = c.get("/conductor")
    assert r.status_code == 200 and f"/decas/{deca_id}" in r.text

    publico = TestClient(c.app, base_url="https://testserver")
    r = publico.get(f"/d/{uid}.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")

    assert c.post(f"/decas/{deca_id}/en-ruta").status_code == 303
    assert "En ruta" in c.get(f"/decas/{deca_id}").text


def test_generar_sin_cargador_ni_envio(
    login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    r = c.post("/decas/nuevo/manual")
    assert r.status_code == 303
    deca_id = _id_de(r.headers["location"])
    # Sin guardar, el cargador provisional no aparece elegido
    assert re.search(r'<option value=""\s+selected', c.get(f"/decas/{deca_id}/editar").text)

    datos = _form("", "2026-10-05", envio_origen=[""], envio_destino=[""], envio_naturaleza=[""],
                  envio_peso_kg=[""])
    r = c.post(f"/decas/{deca_id}/generar", data=datos)
    assert r.status_code == 422
    assert "Elige el cargador contractual" in r.text
    assert "al menos un envío" in r.text
    assert list(settings.pdf_dir.iterdir()) == [] and list(settings.public_dir.iterdir()) == []
    assert "Borrador" in c.get(f"/decas/{deca_id}").text

    # Con cargador pero envío incompleto: los errores del art. 6 vuelven al formulario
    datos = _form(cargador.id, "2026-10-05", envio_peso_kg=[""])
    r = c.post(f"/decas/{deca_id}/generar", data=datos)
    assert r.status_code == 422 and "falta el peso" in r.text
    assert list(settings.pdf_dir.iterdir()) == []


def test_modificar_con_motivo(
    login: Callable[[str, str], TestClient],  # noqa: F811
    deca_generado: Callable[..., Deca], cargador: Cargador,
) -> None:
    d = deca_generado()
    c = login("ana", "1234")
    datos = _form(cargador.id, "2026-10-05", matricula_tractora="5678XYZ")

    r = c.post(f"/decas/{d.id}/modificar", data=datos)
    assert r.status_code == 422 and "motivo" in r.text.lower()

    r = c.post(f"/decas/{d.id}/modificar", data={**datos, "motivo": "Cambio de tractora por avería"})
    assert r.status_code == 303
    nuevo_id = _id_de(r.headers["location"])
    assert nuevo_id != d.id
    r = c.get(f"/decas/{nuevo_id}")
    assert "v2" in r.text and "5678XYZ" in r.text
    uid_nuevo = re.search(r'/d/([0-9a-f-]{36})\.pdf', r.text)
    assert uid_nuevo and uid_nuevo.group(1) != d.uuid_url

    assert c.get(f"/d/{d.uuid_url}.pdf").status_code == 410  # retirada: «sustituido por vN», no el PDF viejo
    assert c.get(f"/d/{uid_nuevo.group(1)}.pdf").status_code == 200
    assert "Sustituido" in c.get(f"/decas/{d.id}").text


def test_fallo_openrouter_crea_borrador(
    login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_conductor: Usuario, cargador: Cargador,
) -> None:
    c = login("pablo", "5678")
    with respx.mock() as mock:
        mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(500, json={"error": "boom"}))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("a.jpg", _jpeg(), "image/jpeg"))])
    assert r.status_code == 303
    deca_id = _id_de(r.headers["location"])
    r = c.get(f"/decas/{deca_id}/editar")
    assert r.status_code == 200
    assert "No se pudo leer la foto" in r.text and "HTTP 500" in r.text


def test_foto_sin_clave_se_adjunta_sin_lectura(
    login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_conductor: Usuario, cargador: Cargador,
) -> None:
    c = login("pablo", "5678")
    c.app.state.settings = settings.model_copy(update={"openrouter_api_key": ""})
    assert "no está configurada" in c.get("/decas/nuevo").text
    with respx.mock(assert_all_mocked=True) as mock:
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("a.jpg", _jpeg(), "image/jpeg"))])
        assert not mock.calls
    deca_id = _id_de(r.headers["location"])
    r = c.get(f"/decas/{deca_id}/editar")
    assert "Foto adjuntada sin lectura automática" in r.text
    assert c.get(f"/decas/{deca_id}").status_code == 200


def test_conductor_ve_sus_deca_sin_cerrar_de_otros_dias(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], login: Callable[[str, str], TestClient],  # noqa: F811
    entregar: Callable[[int], Deca],
) -> None:
    hoy = hoy_madrid(settings)
    manana = deca_generado(fecha_transporte=hoy + timedelta(days=1))  # generado hoy para mañana
    en_ruta = deca_generado(fecha_transporte=hoy - timedelta(days=2))
    decas.marcar_en_ruta(conn, en_ruta.id, usuario_oficina)
    cerrado = deca_generado(fecha_transporte=hoy - timedelta(days=3))
    conn.execute("UPDATE decas SET creado_en = ? WHERE id = ?",
                 (iso_utc(ahora_utc() - timedelta(days=3)), cerrado.id))  # creado el día de su transporte
    entregar(cerrado.id)
    html = login("chofer", "2468").get("/conductor").text
    assert manana.numero in html and en_ruta.numero in html
    assert cerrado.numero not in html


def test_tarjetas_del_conductor_preparadas_para_sin_cobertura(
    client: TestClient, deca_generado: Callable[..., Deca], login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    """app.js adelanta detalle, PDF y QR de cada tarjeta con ``data-offline`` (sw.js las sirve sin red)."""
    d = deca_generado()
    html = login("chofer", "2468").get("/conductor").text
    assert f'data-offline data-pdf-url="/d/{d.uuid_url}.pdf" data-qr-url="/qr/{d.uuid_url}.png"' in html
    sw = client.get("/sw.js").text
    assert 'p === "/conductor"' in sw and "deca-paginas" in sw


def test_formulario_lleva_hoy_para_los_avisos_de_fecha(
    settings: Settings, login: Callable[[str, str], TestClient], usuario_oficina: Usuario,  # noqa: F811
    cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    r = c.get(c.post("/decas/nuevo/manual").headers["location"])
    assert f'data-hoy="{hoy_madrid(settings).isoformat()}"' in r.text


def test_subida_web_guarda_el_original_sin_reducir_solo_si_la_medicion_esta_activa(
    login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_conductor: Usuario, cargador: Cargador,
) -> None:
    c = login("pablo", "5678")
    c.app.state.settings = settings.model_copy(update={"openrouter_api_key": "", "originales_max": 3})
    original = _jpeg()
    r = c.post("/decas/nuevo/foto", files=[("fotos", ("a.jpg", original, "image/jpeg"))])
    assert r.status_code == 303
    guardadas = list(settings.originales_dir.glob("*.img"))
    assert len(guardadas) == 1 and guardadas[0].read_bytes() == original  # tal cual, sin reducir

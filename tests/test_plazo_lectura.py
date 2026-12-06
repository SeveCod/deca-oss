"""El presupuesto de la lectura (``openrouter_presupuesto_s``, por debajo del corte de 90 s de nginx) se cuenta
desde que llega la petición con la foto, no desde que empieza la llamada a OpenRouter: lo que tarde el QR
(zxing por teselas en una foto grande) se descuenta."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from PIL import Image

from deca.config import Settings
from deca.extraccion import extraer_campos, qr_lector
from deca.models import Cargador, Usuario

URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"openrouter_api_key": "sk-or-prueba",
                                       "openrouter_base_url": "https://openrouter.test/api/v1"})


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(buf, format="JPEG")
    return buf.getvalue()


def _respuesta() -> httpx.Response:
    campos = {c: {"valor": None, "confianza": "baja"} for c in ("origen", "destino", "naturaleza", "peso_kg",
                                                                "cargador_texto", "fecha")}
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(campos)}}]})


def _reloj_con_qr_lento(monkeypatch: pytest.MonkeyPatch, segundos_qr: float) -> list[float]:
    """Reloj falso del plazo que solo avanza cuando se lee el QR por primera vez (``segundos_qr``)."""
    ahora = [1000.0]
    monkeypatch.setattr("deca.extraccion.openrouter._ahora", lambda: ahora[0])
    original = qr_lector.textos_en_foto

    def lento(datos: bytes) -> list[str]:
        if ahora[0] == 1000.0:
            ahora[0] += segundos_qr
        return original(datos)

    monkeypatch.setattr("deca.extraccion.qr_lector.textos_en_foto", lento)
    return ahora


def _timeouts_de_openrouter(mock: respx.MockRouter) -> list[float]:
    timeouts: list[float] = []

    def responder(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"]["read"])
        return _respuesta()

    mock.post(URL_OPENROUTER).mock(side_effect=responder)
    return timeouts


def test_el_qr_lento_se_descuenta_del_presupuesto(
    login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reloj_con_qr_lento(monkeypatch, segundos_qr=50.0)
    c = login("ana", "1234")
    with respx.mock() as mock:
        timeouts = _timeouts_de_openrouter(mock)
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", _jpeg(), "image/jpeg"))])
    assert r.status_code == 303
    # 80 s desde que llegó la foto, menos 50 del QR: quedan 30 (sin descontar, serían los 60 de OPENROUTER_TIMEOUT_S)
    assert timeouts == [pytest.approx(30.0)]


def test_si_el_qr_agota_el_presupuesto_no_se_llama_a_openrouter(
    login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reloj_con_qr_lento(monkeypatch, segundos_qr=85.0)
    c = login("ana", "1234")
    with respx.mock(assert_all_called=False) as mock:
        timeouts = _timeouts_de_openrouter(mock)
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", _jpeg(), "image/jpeg"))])
    # Sin tiempo no se llama (nginx ya habría cortado); el borrador se crea igual, con la línea a mano
    assert timeouts == [] and r.status_code == 303 and "/editar" in r.headers["location"]


def test_extraer_campos_respeta_el_plazo_que_le_pasan(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    ahora = [500.0]
    monkeypatch.setattr("deca.extraccion.openrouter._ahora", lambda: ahora[0])
    vistos: list[Any] = []

    class Cliente:
        def post(self, url: str, **kw: Any) -> httpx.Response:
            vistos.append(kw["timeout"])
            return _respuesta()

    extraer_campos(b"jpeg", settings, client=Cliente(), plazo=520.0)  # type: ignore[arg-type]
    assert vistos == [pytest.approx(20.0)]

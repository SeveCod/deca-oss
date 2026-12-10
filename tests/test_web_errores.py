"""Páginas de error propias (en castellano, con la CSP de la app) en vez del texto plano o el JSON de FastAPI."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Usuario
from deca.services import decas
from deca.web.app import create_app


@pytest.fixture
def oficina(settings: Settings, usuario_oficina: Usuario) -> Iterator[TestClient]:
    """Cliente que no relanza las excepciones del servidor: así se ve la respuesta que recibe el navegador."""
    with TestClient(create_app(settings), base_url="https://testserver", follow_redirects=False,
                    raise_server_exceptions=False) as c:
        assert c.post("/login", data={"usuario": "ana", "pin": "1234"}).status_code == 303
        yield c


@pytest.mark.parametrize("error", [PermissionError("sin permiso"), sqlite3.OperationalError("database is locked")])
def test_fallo_de_disco_o_bd_da_pagina_503(
    oficina: TestClient, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    def falla(*a: object, **kw: object) -> None:
        raise error

    monkeypatch.setattr(decas, "buscar", falla)
    r = oficina.get("/decas")
    assert r.status_code == 503 and "text/html" in r.headers["content-type"]
    assert "No se ha guardado ni emitido nada" in r.text and "Content-Security-Policy" in r.headers


def test_error_inesperado_da_pagina_500(oficina: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def falla(*a: object, **kw: object) -> None:
        raise RuntimeError("fallo interno")

    monkeypatch.setattr(decas, "buscar", falla)
    r = oficina.get("/decas")
    assert r.status_code == 500 and "text/html" in r.headers["content-type"] and "Error interno" in r.text
    assert "fallo interno" not in r.text  # el detalle va al log, no a la página
    assert "Content-Security-Policy" in r.headers


def test_id_no_numerico_da_pagina_404_en_castellano(oficina: TestClient) -> None:
    r = oficina.get("/decas/abc")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"] and "No encontrado" in r.text


def test_formulario_publico_incompleto_da_pagina_422(oficina: TestClient) -> None:
    r = oficina.post("/v/00000000-0000-4000-8000-000000000000")
    assert r.status_code == 422 and "text/html" in r.headers["content-type"] and "Field required" not in r.text


@pytest.mark.parametrize("datos", [b"", b"no soy una imagen", b"%PDF-1.7 hola"])
def test_importar_foto_que_no_es_imagen_lo_dice(oficina: TestClient, datos: bytes) -> None:
    """Antes decía «No encuentro un QR… Acércate», como si fuera una foto desenfocada."""
    r = oficina.post("/api/terceros/importar-foto", files={"foto": ("a.jpg", datos, "image/jpeg")})
    assert r.status_code == 422 and "no es una foto" in r.json()["motivo"]


def test_desvincular_sin_telegram_no_dice_que_desvinculo(
    oficina: TestClient, usuario_conductor: Usuario,
) -> None:
    r = oficina.post(f"/usuarios/{usuario_conductor.id}/telegram/desvincular")
    assert r.status_code == 303 and r.headers["location"].endswith("sin_telegram")

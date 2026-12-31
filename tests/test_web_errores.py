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
    assert "base de datos ocupada" in r.text and "Content-Security-Policy" in r.headers
    # Un fallo a mitad de una transacción puede haber guardado algo: la página no lo niega (df34f24)
    assert "No se ha guardado" not in r.text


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


def test_subida_que_pasa_del_tope_da_413_sin_leerla_entera(oficina: TestClient) -> None:
    """El tope de nginx (25 MB) también en la app: con Docker se puede llegar a uvicorn sin nginx."""
    from deca.web.app import MAX_CUERPO

    grande = b"\xff" * (MAX_CUERPO + 1)
    r = oficina.post("/decas/nuevo/foto", files={"fotos": ("a.jpg", grande, "image/jpeg")})
    assert r.status_code == 413 and "text/html" in r.headers["content-type"] and "25 MB" in r.text


def test_subida_por_trozos_sin_content_length_tambien_se_corta(oficina: TestClient) -> None:
    from deca.web.app import MAX_CUERPO

    def trozos() -> Iterator[bytes]:
        yield b"--zzz\r\nContent-Disposition: form-data; name=\"foto\"; filename=\"a.jpg\"\r\n\r\n"
        for _ in range(MAX_CUERPO // (1 << 20) + 2):
            yield b"x" * (1 << 20)

    r = oficina.post("/api/terceros/importar-foto", content=trozos(),
                     headers={"Content-Type": "multipart/form-data; boundary=zzz"})
    assert r.status_code == 413


def test_todas_las_paginas_enlazan_el_codigo_fuente(settings: Settings) -> None:
    """AGPL-3.0 §13: quien usa la app por la red tiene que poder conseguir su código (también sin sesión)."""
    with TestClient(create_app(settings), base_url="https://testserver") as c:
        r = c.get("/login")
    assert 'href="https://github.com/SeveCod/deca-oss"' in r.text and "Código fuente" in r.text


def test_el_enlace_al_codigo_se_configura(settings: Settings) -> None:
    s = settings.model_copy(update={"codigo_fuente_url": "https://git.example.com/mi-fork"})
    with TestClient(create_app(s), base_url="https://testserver") as c:
        assert 'href="https://git.example.com/mi-fork"' in c.get("/login").text


def test_errores_de_la_api_son_json(oficina: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from deca.services import terceros

    def falla(*a: object, **kw: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(terceros, "importar_desde_foto", falla)
    r = oficina.post("/api/terceros/importar-foto", files={"foto": ("a.jpg", b"x", "image/jpeg")})
    assert r.status_code == 503 and r.json()["ok"] is False and "base de datos" in r.json()["motivo"]


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), RuntimeError("x")])
def test_el_log_de_un_error_no_lleva_el_token_de_la_ruta(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception,
) -> None:
    """/c/<token> y /telegram/webhook/<secreto>: la ruta con el secreto no puede acabar en el journal."""
    from deca.services import fichas

    def falla(*a: object, **kw: object) -> None:
        raise error

    monkeypatch.setattr(fichas, "cargador_por_enlace", falla)
    with TestClient(create_app(settings), base_url="https://testserver", raise_server_exceptions=False) as c:
        assert c.get("/c/token-secreto-de-prueba").status_code in (500, 503)
    assert "token-secreto-de-prueba" not in caplog.text and "/c/***" in caplog.text


def test_el_log_de_un_error_de_dominio_no_lleva_el_token_de_la_ruta(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """El manejador de ``DecaError`` también registra la ruta: con el secreto tapado."""
    from deca.services import fichas

    def falla(*a: object, **kw: object) -> None:
        raise decas.DecaError("fallo de dominio")

    monkeypatch.setattr(fichas, "cargador_por_enlace", falla)
    with TestClient(create_app(settings), base_url="https://testserver", raise_server_exceptions=False) as c:
        assert c.get("/c/token-secreto-de-prueba").status_code == 409
    assert "token-secreto-de-prueba" not in caplog.text and "/c/***" in caplog.text


def test_el_log_de_un_post_de_otro_origen_no_lleva_el_token(
    settings: Settings, caplog: pytest.LogCaptureFixture,
) -> None:
    """El webhook de Telegram queda fuera de esta regla (no es un navegador); ``/c/<token>`` no."""
    with TestClient(create_app(settings), base_url="https://testserver") as c:
        r = c.post("/c/token-secreto-de-prueba",
                   headers={"Origin": "https://otro.example.com", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert "token-secreto-de-prueba" not in caplog.text and "/c/***" in caplog.text


@pytest.mark.parametrize("error", [RuntimeError("fallo interno"), sqlite3.OperationalError("database is locked")])
def test_una_rafaga_de_5xx_tira_healthz(oficina: TestClient, monkeypatch: pytest.MonkeyPatch,
                                        error: Exception) -> None:
    """Los 500/503 repetidos solo iban al log: ahora /healthz da 503 (motivo fijo, sin detalle) y ``vigilar``
    avisa y corta el latido. Se cuentan en memoria: la BD y el disco son justo lo que falla en un 503."""
    from deca.web import routes_publico

    def falla(*a: object, **kw: object) -> None:
        raise error

    monkeypatch.setattr(decas, "buscar", falla)
    assert (routes_publico.RAFAGA_ERRORES, routes_publico.RAFAGA_VENTANA_S) == (5, 15 * 60)  # lo que dice la doc
    for _ in range(4):
        assert oficina.get("/decas").status_code >= 500
    assert oficina.get("/healthz").status_code == 200  # uno suelto (o cuatro) no es una ráfaga
    assert oficina.get("/decas").status_code >= 500
    r = oficina.get("/healthz")
    assert r.status_code == 503 and r.json() == {"ok": False, "motivo": "errores"}
    # Pasada la ventana, vuelve a 200 sin reiniciar la app
    ahora = routes_publico._errores_5xx[-1] + routes_publico.RAFAGA_VENTANA_S + 1
    assert not routes_publico.rafaga_de_errores(ahora)
    assert routes_publico.rafaga_de_errores(routes_publico._errores_5xx[-1])


def test_los_4xx_no_cuentan_como_rafaga(oficina: TestClient) -> None:
    from deca.web import routes_publico

    for _ in range(routes_publico.RAFAGA_ERRORES + 2):
        assert oficina.get("/decas/abc").status_code == 404
    assert oficina.get("/healthz").status_code == 200

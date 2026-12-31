"""Guardias de los invariantes que CLAUDE.md da por protegidos y que una auditoría por mutación encontró sin test:
cada uno de estos falla si se rompe la regla en el código (rótulos del PDF, 5 MB, CSP, plantillas sin código en
línea, inventario de rutas públicas, SSRF con IP mezcladas, PIN y token fuera de los logs, Telegram nunca en
línea desde una ruta)."""

from __future__ import annotations

import ast
import io
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pypdf import PdfReader

from deca.config import Settings
from deca.models import Cargador, Deca, Usuario
from deca.services import decas, fichas, terceros
from deca.web.app import create_app

RAIZ = Path(__file__).resolve().parent.parent
WEB = RAIZ / "deca" / "web"


# ---------------------------------------------------------------- PDF: rótulos en su caja, 5 MB, solo el QR


def _textos_con_x(pdf: bytes) -> list[tuple[str, float]]:
    """Fragmentos de texto de la página 1 con su coordenada x en la página."""
    trozos: list[tuple[str, float]] = []

    def visitor(texto: str, cm: list[float], tm: list[float], *_: object) -> None:
        if texto.strip():
            trozos.append((texto.strip(), tm[4] * cm[0] + cm[4]))

    PdfReader(io.BytesIO(pdf)).pages[0].extract_text(visitor_text=visitor)
    return trozos


def _x(trozos: list[tuple[str, float]], buscado: str) -> float:
    xs = [x for t, x in trozos if buscado in t]
    assert xs, f"«{buscado}» no aparece en el PDF"
    return xs[0]


def test_cada_parte_en_su_caja_con_su_rotulo(
    settings: Settings, cargador: Cargador, deca_generado: Callable[..., Deca]
) -> None:
    """Art. 6 a) y b): «Cargador contractual» con los datos del cargador, «Transportista efectivo» con los del
    transportista, en cajas distintas. Buscar las cadenas sueltas en el texto no basta: intercambiarlas pasaría."""
    d = deca_generado()
    assert d.ruta_pdf is not None
    pdf = (settings.data_dir / d.ruta_pdf).read_bytes()
    trozos = _textos_con_x(pdf)
    mitad = float(PdfReader(io.BytesIO(pdf)).pages[0].mediabox.width) / 2
    izquierda = [_x(trozos, "Cargador contractual"), _x(trozos, cargador.nif), _x(trozos, cargador.razon_social)]
    derecha = [_x(trozos, "Transportista efectivo"), _x(trozos, d.transportista_nif),
               _x(trozos, d.transportista_razon_social)]
    assert all(x < mitad for x in izquierda), (izquierda, mitad)
    assert all(x >= mitad for x in derecha), (derecha, mitad)


def test_tope_legal_de_5_mb() -> None:
    assert decas.TAMANO_MAX_PDF == 5 * 1024 * 1024


def test_ninguna_pagina_lleva_mas_imagen_que_el_qr(
    settings: Settings, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()
    assert d.ruta_pdf is not None
    paginas = PdfReader(io.BytesIO((settings.data_dir / d.ruta_pdf).read_bytes())).pages
    assert sum(len(p.images) for p in paginas) == 1


# ---------------------------------------------------------------- CSP y plantillas

CSP_ESPERADA = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


def test_csp_literal(client: TestClient) -> None:  # noqa: F811
    """Comparada con un literal escrito aquí: compararla con la constante del código no detecta que se relaje."""
    assert client.get("/login").headers["content-security-policy"] == CSP_ESPERADA


_SCRIPT_EN_LINEA = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
_ATRIBUTO_PROHIBIDO = re.compile(r"""\s(style|on[a-z]+)\s*=\s*["']""", re.IGNORECASE)


@pytest.mark.parametrize("plantilla", sorted((WEB / "templates").rglob("*.html")), ids=lambda p: p.name)
def test_plantillas_sin_codigo_ni_estilo_en_linea(plantilla: Path) -> None:
    html = plantilla.read_text(encoding="utf-8")
    assert not _SCRIPT_EN_LINEA.search(html), "<script> en línea: la CSP lo bloquea"
    assert not _ATRIBUTO_PROHIBIDO.search(html), "style= u on…= en línea: la CSP lo bloquea"


# ---------------------------------------------------------------- inventario de rutas sin sesión

# Lo público sin sesión, según CLAUDE.md. Una ruta nueva sin sesión hace fallar este test: o exige sesión y rol,
# o se añade aquí a propósito (y a CLAUDE.md).
PUBLICAS = {
    ("GET", "/login"), ("POST", "/login"), ("POST", "/logout"),
    ("GET", "/d/{fichero}"), ("HEAD", "/d/{fichero}"), ("GET", "/qr/{fichero}"), ("HEAD", "/qr/{fichero}"),
    ("GET", "/v/{uuid}"), ("POST", "/v/{uuid}"), ("GET", "/c/{token}"), ("GET", "/c/{token}/{fichero}"),
    ("GET", "/healthz"), ("HEAD", "/healthz"), ("GET", "/manifest.webmanifest"), ("GET", "/sw.js"),
    ("GET", "/api/viajes"), ("POST", "/telegram/webhook/{secret}"),
}
_DEPENDENCIAS_DE_SESION = {"usuario_actual", "requiere_oficina"}


def _rutas(rutas: list[object]) -> Iterator[APIRoute]:
    for r in rutas:
        if isinstance(r, APIRoute):
            yield r
        else:
            hijas = getattr(getattr(r, "original_router", None), "routes", None) or getattr(r, "routes", None)
            if hijas:
                yield from _rutas(hijas)


def _dependencias(dependant: object) -> set[str]:
    nombres: set[str] = set()
    for d in getattr(dependant, "dependencies", []):
        nombres.add(getattr(d.call, "__name__", ""))
        nombres |= _dependencias(d)
    return nombres


def test_solo_las_rutas_publicas_previstas_van_sin_sesion(settings: Settings) -> None:
    rutas = list(_rutas(create_app(settings).routes))
    assert len(rutas) > 40, "el recorrido de rutas no encuentra los routers incluidos"
    sin_sesion = {
        (m, r.path) for r in rutas if not (_dependencias(r.dependant) & _DEPENDENCIAS_DE_SESION)
        for m in r.methods
    }
    assert sin_sesion == PUBLICAS


# ---------------------------------------------------------------- SSRF: todas las IP del nombre, públicas


def test_un_nombre_con_una_ip_publica_y_otra_privada_se_rechaza(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terceros, "_direcciones", lambda host: ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(terceros.DescargaFallida, match="red privada"):
        terceros.comprobar_url("https://pdf.ejemplo.com/x.pdf")


# ---------------------------------------------------------------- PIN y token fuera de los logs

PIN_RARO = "731905"


@pytest.fixture
def con_pin_raro(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Persona Ejemplo", usuario="ejemplo", pin=PIN_RARO, rol="conductor")


def _en_logs(caplog: pytest.LogCaptureFixture, secreto: str) -> bool:
    return any(secreto in r.getMessage() for r in caplog.records)


def test_login_web_no_loguea_el_pin(
    client: TestClient, con_pin_raro: Usuario, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    with caplog.at_level(logging.DEBUG):
        assert client.post("/login", data={"usuario": "ejemplo", "pin": PIN_RARO}).status_code == 303
        client.post("/logout")
        client.post("/login", data={"usuario": "ejemplo", "pin": "864209"})
    assert caplog.records, "sin registros no se comprueba nada"
    assert not _en_logs(caplog, PIN_RARO) and not _en_logs(caplog, "864209")


def test_cambio_de_pin_por_oficina_no_loguea_el_pin(
    login: Callable[[str, str], TestClient], usuario_oficina: Usuario, con_pin_raro: Usuario,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    c = login("ana", "1234")
    with caplog.at_level(logging.DEBUG):
        assert c.post(f"/usuarios/{con_pin_raro.id}/pin", data={"pin": "582047"}).status_code == 303
    assert caplog.records and not _en_logs(caplog, "582047")


def test_api_viajes_no_loguea_el_token_recibido(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    s = settings.model_copy(update={"deca_export_token": "token-de-exportacion-de-pruebas"})
    with TestClient(create_app(s), base_url="https://testserver") as c, caplog.at_level(logging.DEBUG):
        r = c.get("/api/viajes", params={"desde": "2026-10-01", "hasta": "2026-10-31"},
                  headers={"Authorization": "Bearer token-equivocado-9f3a"})
    assert r.status_code == 401
    assert caplog.records and not _en_logs(caplog, "token-equivocado-9f3a")


# ---------------------------------------------------------------- Telegram nunca en línea desde una ruta web


def test_las_rutas_web_no_llaman_a_telegram_en_linea() -> None:
    """Las rutas solo encolan: a ``telegram`` se le pasa una función a ``background.add_task`` (o se usa
    ``telegram.html`` para escapar texto). Cualquier llamada directa a ``telegram.<algo>(...)`` falla aquí."""
    permitidas = {"html"}
    for fichero in sorted(WEB.glob("routes_*.py")):
        for nodo in ast.walk(ast.parse(fichero.read_text(encoding="utf-8"))):
            if (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
                    and isinstance(nodo.func.value, ast.Name) and nodo.func.value.id == "telegram"):
                assert nodo.func.attr in permitidas, f"{fichero.name}:{nodo.lineno} llama a telegram.{nodo.func.attr}"


def _q(*estados: str) -> str:
    return r"\s*,\s*".join(rf"""["']{e}["']""" for e in estados)


@pytest.mark.parametrize(("estados", "permitidas"), [
    # entregar_vencidos y la búsqueda de abiertos en services/decas.py: otra regla, no «modificable»
    (("generado", "en_ruta"), {"services/decas.py"}),
    (("borrador", "generado", "en_ruta"), set()),
    (("borrador", "sustituido"), set()),
    (("sustituido", "anulado", "entregado"), set()),
    (("entregado", "anulado", "sustituido"), set()),  # el orden en que lo tenía el SQL de la purga
])
def test_las_listas_de_estados_viven_en_un_solo_sitio(estados: tuple[str, ...], permitidas: set[str]) -> None:
    """Botones, rutas y servicio usan ``decas.ESTADOS_MODIFICABLES``, ``ESTADOS_ANULABLES`` y
    ``ESTADOS_SIN_DOCUMENTO``: con la lista copiada a mano en cada sitio el botón y la regla podían divergir."""
    raiz = Path(__file__).parent.parent / "deca"
    literal = re.compile(rf"[(\[]\s*{_q(*estados)}\s*[)\]]")
    copias = [f"{f.relative_to(raiz)}:{n}" for f in [*raiz.rglob("*.py"), *raiz.rglob("*.html")]
              for n, linea in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
              if literal.search(linea) and "ESTADOS_" not in linea]
    assert [c for c in copias if c.split(":")[0] not in permitidas] == []
    from deca.services import decas

    assert decas.ESTADOS_ANULABLES == ("borrador", "generado", "en_ruta")
    assert decas.ESTADOS_SIN_DOCUMENTO == ("borrador", "sustituido")
    assert decas.ESTADOS_FINALIZADOS == ("sustituido", "anulado", "entregado")

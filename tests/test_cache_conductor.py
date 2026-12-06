"""Tras modificar un DeCA, el móvil del conductor no se queda con la versión sustituida:
redirección a la vigente y URL de las sustituidas para borrarlas de la caché."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Deca, Usuario
from deca.services import decas


def _retiradas(html: str) -> list[str]:
    m = re.search(r'data-retiradas="([^"]*)"', html)
    return m.group(1).split() if m else []


def test_conductor_que_abre_una_version_sustituida_va_a_la_vigente(
    tres_versiones: tuple[Deca, Deca, Deca], conductor_asignado: Usuario,
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    v1, v2, v3 = tres_versiones
    c = login("chofer", "2468")
    for vieja in (v1, v2):
        r = c.get(f"/decas/{vieja.id}")
        assert r.status_code == 303 and r.headers["location"] == f"/decas/{v3.id}"
    assert c.get(f"/decas/{v3.id}").status_code == 200


def test_oficina_sigue_viendo_la_version_historica(
    tres_versiones: tuple[Deca, Deca, Deca],
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    v1, v2, _ = tres_versiones
    r = login("ana", "1234").get(f"/decas/{v1.id}")
    assert r.status_code == 200 and f'href="/decas/{v2.id}">Ver la versión vigente' in r.text


def test_la_version_vigente_lista_las_urls_de_las_sustituidas_para_borrarlas_de_la_cache(
    tres_versiones: tuple[Deca, Deca, Deca], conductor_asignado: Usuario,
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    v1, v2, v3 = tres_versiones
    html = login("chofer", "2468").get(f"/decas/{v3.id}").text
    retiradas = _retiradas(html)
    for vieja in (v1, v2):
        assert {f"/d/{vieja.uuid_url}.pdf", f"/qr/{vieja.uuid_url}.png", f"/decas/{vieja.id}"} <= set(retiradas)
    assert not any(v3.uuid_url in u or u == f"/decas/{v3.id}" for u in retiradas)  # la vigente se queda
    assert f'data-pdf-url="/d/{v3.uuid_url}.pdf"' in html  # y se precachea (app.js prepararOffline)


def test_un_deca_sin_versiones_anteriores_no_lleva_retiradas(
    deca_generado: Callable[..., Deca], conductor_asignado: Usuario,
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    d = deca_generado()
    assert "data-retiradas" not in login("chofer", "2468").get(f"/decas/{d.id}").text


def test_el_service_worker_pide_el_pdf_a_la_red_y_purga_lo_retirado(client: TestClient) -> None:  # noqa: F811
    """El JS no tiene suite: se fija lo esencial del contrato (la prueba real es Playwright en el deploy)."""
    sw = client.get("/sw.js").text
    assert "pdfRedPrimero" in sw and "410" in sw and "cache.delete(req)" in sw
    js = client.get("/static/app.js").text
    assert "data-retiradas" in js


def test_si_la_ultima_esta_anulada_el_conductor_va_a_la_ficha_anulada_con_el_aviso(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    tres_versiones: tuple[Deca, Deca, Deca], conductor_asignado: Usuario,
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    v1, _, v3 = tres_versiones
    decas.anular(conn, settings, v3.id, "Viaje cancelado", usuario_oficina)
    c = login("chofer", "2468")
    r = c.get(f"/decas/{v1.id}")
    assert r.status_code == 303 and r.headers["location"] == f"/decas/{v3.id}"
    html = c.get(f"/decas/{v3.id}").text
    assert re.search(r'<p class="anulado-banda"[^>]*>\s*ANULADO — no válido para circular', html)
    assert "data-pdf-url" not in html  # ni QR ni PDF que enseñar

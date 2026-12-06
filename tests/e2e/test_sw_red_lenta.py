"""Service worker con red lenta (Chromium real): el PDF guardado sale en < 4 s y un 410 tardío lo purga;
un 5xx sirve la copia sin borrarla. Opt-in: ver ``tests/e2e/conftest.py``."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest

from deca.config import Settings
from deca.models import Deca, DecaForm, Usuario
from deca.services import decas
from e2e.apoyo import RETRASO_S, RedLenta, conductor_con_pdf_guardado, en_cache, esperar, fetch

sync_api = pytest.importorskip("playwright.sync_api")


def test_un_503_sirve_el_pdf_guardado_y_no_lo_borra(
    servidor: tuple[str, RedLenta], conductor_asignado: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    base, red = servidor
    d = deca_generado()
    pdf = f"/d/{d.uuid_url}.pdf"
    with sync_api.sync_playwright() as p:
        nav, pagina = conductor_con_pdf_guardado(p, base, d)
        red.error503 = True
        res = fetch(pagina, pdf)
        assert res["status"] == 200 and res["pdf"] == "%PDF" and res["ms"] < 1000, res
        pagina.wait_for_timeout(500)
        assert en_cache(pagina, pdf), "un 5xx no debe borrar la copia"
        # Sin copia, el 5xx llega tal cual
        otro = "/d/0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d.pdf"
        assert fetch(pagina, otro)["status"] == 503
        nav.close()


def test_pdf_guardado_sale_rapido_con_red_lenta_y_un_410_tardio_lo_purga(
    servidor: tuple[str, RedLenta], conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    conductor_asignado: Usuario, hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    base, red = servidor
    v1 = deca_generado()
    pdf_v1 = f"/d/{v1.uuid_url}.pdf"
    with sync_api.sync_playwright() as p:
        # Con buena red: el detalle registra el SW y guarda el PDF (app.js prepararOffline)
        nav, pagina = conductor_con_pdf_guardado(p, base, v1)

        # Red lenta (10 s): el PDF guardado sale antes de 4 s
        red.activa = True
        res = fetch(pagina, pdf_v1)
        assert res["status"] == 200 and res["pdf"] == "%PDF" and res["ms"] < 4000, res

        # Se modifica: la URL de v1 da 410, pero llega tarde. Sale la copia a tiempo y el 410 la purga después
        decas.modificar(conn, settings, v1.id, hacer_form(), "Cambio de destino", usuario_oficina)
        res = fetch(pagina, pdf_v1)
        assert res["ms"] < 4000, res
        assert esperar(lambda: not en_cache(pagina, pdf_v1), RETRASO_S + 5), "el 410 tardío no purgó la copia"

        # Ya sin copia y con red lenta, se espera a la red: el 410 llega entero, no un PDF viejo
        assert fetch(pagina, pdf_v1)["status"] == 410
        nav.close()

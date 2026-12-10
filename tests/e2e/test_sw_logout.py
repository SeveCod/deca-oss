"""Cerrar sesión no deja en el móvil las copias de DeCA de terceros (Chromium real). Opt-in: ver
``tests/e2e/conftest.py``."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from deca.models import Deca, Usuario
from e2e.apoyo import RedLenta, conductor_con_pdf_guardado, en_cache, esperar

sync_api = pytest.importorskip("playwright.sync_api")

TERCERO = ["/terceros/1/pdf", "/terceros/1/qr.png"]


def test_logout_borra_las_copias_de_terceros_y_conserva_el_shell(
    servidor: tuple[str, RedLenta], conductor_asignado: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    base, _ = servidor
    d = deca_generado()
    with sync_api.sync_playwright() as p:
        nav, pagina = conductor_con_pdf_guardado(p, base, d)
        # Lo que sw.js guarda cache-first al abrir un DeCA de tercero
        pagina.evaluate("""async (urls) => { const c = await caches.open('deca-v1');
            for (const u of urls) await c.put(u, new Response('copia', {status: 200})); }""", TERCERO)
        assert all(en_cache(pagina, u) for u in TERCERO)

        pagina.click('form[action="/logout"] button')
        pagina.wait_for_url("**/login*")
        assert esperar(lambda: not any(en_cache(pagina, u) for u in TERCERO), 5), "quedan copias de terceros"
        assert en_cache(pagina, "/static/app.css"), "el shell estático debe seguir en la caché"
        assert en_cache(pagina, f"/d/{d.uuid_url}.pdf"), "el PDF público propio no hace falta borrarlo"
        nav.close()

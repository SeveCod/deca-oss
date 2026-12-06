"""Apoyo de los tests e2e (Chromium real con Playwright): middleware de red simulada y helpers de página."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from typing import Any

from deca.models import Deca

RETRASO_S = 10.0


class RedLenta:
    """Middleware ASGI sobre ``/d/``: con ``activa``, retrasa ``RETRASO_S``; con ``error503``, responde 503 al
    instante (uvicorn o Cloudflare caídos)."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.activa = False
        self.error503 = False

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/d/"):
            if self.error503:
                await send({"type": "http.response.start", "status": 503,
                            "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await send({"type": "http.response.body", "body": b"Servicio no disponible"})
                return
            if self.activa:
                await asyncio.sleep(RETRASO_S)
        await self.app(scope, receive, send)


def esperar(condicion: Callable[[], bool], segundos: float) -> bool:
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.25)
    return condicion()


def en_cache(pagina: Any, url: str) -> bool:
    return bool(pagina.evaluate("async (u) => !!(await (await caches.open('deca-v1')).match(u))", url))


def fetch(pagina: Any, url: str) -> dict[str, Any]:
    """``fetch`` desde la página (pasa por el SW): estado, milisegundos y los 4 primeros bytes del cuerpo."""
    return dict(pagina.evaluate("""async (u) => { const t0 = performance.now(); const r = await fetch(u);
        const b = new Uint8Array(await r.arrayBuffer());
        return {status: r.status, ms: performance.now() - t0, pdf: String.fromCharCode(...b.slice(0, 4))}; }""", url))


def sesion(p: Any, base: str, usuario: str, pin: str) -> tuple[Any, Any]:
    """Chromium (``DECA_E2E_CHROMIUM`` si la versión de Playwright no casa con el instalado) con sesión abierta."""
    nav = p.chromium.launch(executable_path=os.environ.get("DECA_E2E_CHROMIUM") or None)
    pagina = nav.new_context(viewport={"width": 390, "height": 800}).new_page()
    pagina.goto(f"{base}/login")
    pagina.fill("[name=usuario]", usuario)
    pagina.fill("[name=pin]", pin)
    pagina.click("button[type=submit]")
    pagina.wait_for_load_state("networkidle")
    return nav, pagina


def conductor_con_pdf_guardado(p: Any, base: str, deca: Deca) -> tuple[Any, Any]:
    """Conductor con el SW controlando la página y el PDF del DeCA en la caché."""
    nav, pagina = sesion(p, base, "chofer", "2468")
    pagina.goto(f"{base}/decas/{deca.id}")
    assert esperar(lambda: en_cache(pagina, f"/d/{deca.uuid_url}.pdf"), 10)
    pagina.reload()
    assert esperar(lambda: bool(pagina.evaluate("!!navigator.serviceWorker.controller")), 10)
    return nav, pagina

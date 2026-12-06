"""Tests e2e (opt-in): sin ``DECA_E2E=1`` no se recogen. Para lanzarlos:
    DECA_E2E=1 uv run --with playwright pytest tests/e2e -q
Si la versión de Playwright no coincide con el Chromium instalado, ``DECA_E2E_CHROMIUM=<ruta al ejecutable>``.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn

from deca.config import Settings
from e2e.apoyo import RedLenta

if os.environ.get("DECA_E2E") != "1":
    collect_ignore_glob = ["test_*.py"]


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def settings(settings: Settings) -> Settings:
    # http en 127.0.0.1 es contexto seguro para el service worker; la cookie no lleva Secure sin https
    return settings.model_copy(update={"base_url": f"http://127.0.0.1:{_puerto_libre()}"})


@pytest.fixture
def servidor(settings: Settings) -> Iterator[tuple[str, RedLenta]]:
    """La app real en un hilo, detrás de ``RedLenta``: ``(base_url, red)``."""
    from deca.web.app import create_app

    red = RedLenta(create_app(settings))
    puerto = int(settings.base_url.rsplit(":", 1)[1])
    server = uvicorn.Server(uvicorn.Config(red, host="127.0.0.1", port=puerto, log_level="warning"))
    hilo = threading.Thread(target=server.run, daemon=True)
    hilo.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield settings.base_url, red
    server.should_exit = True
    hilo.join(timeout=5)

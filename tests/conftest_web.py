"""Fixtures de la capa web (se importan explícitamente desde los test_web_*.py).

El cliente usa ``https://testserver`` porque la cookie de sesión lleva ``Secure`` cuando
``BASE_URL`` es https (la fixture ``settings`` usa ``https://deca.test``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.web.app import create_app


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="https://testserver", follow_redirects=False) as c:
        yield c


@pytest.fixture
def login(client: TestClient) -> Callable[[str, str], TestClient]:
    """``login("ana", "1234")`` entra con ese usuario y devuelve el cliente con la cookie puesta."""

    def _entrar(usuario: str, pin: str) -> TestClient:
        r = client.post("/login", data={"usuario": usuario, "pin": pin})
        assert r.status_code == 303, r.text
        return client

    return _entrar

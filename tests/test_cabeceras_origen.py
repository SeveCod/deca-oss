"""CSP en todas las respuestas de la app y rechazo de POST que vienen de otra web (defensa CSRF)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.models import Usuario
from deca.web.app import CSP


def test_csp_en_html(client: TestClient) -> None:  # noqa: F811
    r = client.get("/login")
    assert r.headers["content-security-policy"] == CSP
    assert "<script>" not in r.text  # nada en línea que la CSP bloquearía


@pytest.mark.parametrize("ruta", ["/login", "/static/app.js", "/healthz"])
def test_nosniff_y_referrer_policy_sin_depender_del_proxy(client: TestClient, ruta: str) -> None:  # noqa: F811
    """La plantilla de nginx las pone, pero con Docker detrás de Caddy o Traefik dependían del operador."""
    r = client.get(ruta)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"


@pytest.mark.parametrize("cabeceras", [
    {"Sec-Fetch-Site": "same-site"},     # otro subdominio de ejemplo.com
    {"Sec-Fetch-Site": "cross-site"},
    {"Origin": "https://taller.ejemplo.com"},
])
def test_post_de_otro_origen_se_rechaza(
    login: Callable[[str, str], TestClient], usuario_oficina: Usuario, cabeceras: dict[str, str],  # noqa: F811
) -> None:
    c = login("ana", "1234")
    r = c.post(f"/usuarios/{usuario_oficina.id}/pin", data={"pin": "9999"}, headers=cabeceras)
    assert r.status_code == 403
    login("ana", "1234")  # el PIN no cambió
    # Control: la misma petición desde la propia app sí cambia el PIN
    ok = c.post(f"/usuarios/{usuario_oficina.id}/pin", data={"pin": "9999"}, headers={"Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 303
    login("ana", "9999")


@pytest.mark.parametrize("cabeceras", [
    {"Sec-Fetch-Site": "same-origin"},
    {"Sec-Fetch-Site": "none"},
    {"Origin": "https://deca.test"},  # BASE_URL de los tests
    {},                                # clientes sin estas cabeceras (curl, tests)
])
def test_post_del_mismo_origen_pasa(client: TestClient, cabeceras: dict[str, str]) -> None:  # noqa: F811
    r = client.post("/login", data={"usuario": "nadie", "pin": "0000"}, headers=cabeceras)
    assert r.status_code != 403


def test_webhook_de_telegram_exento(client: TestClient) -> None:  # noqa: F811
    r = client.post("/telegram/webhook/x", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert "otro origen" not in r.text

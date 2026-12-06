"""Página pública de verificación ``/v/<uuid>``: estado, huella y comprobación de un PDF subido."""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from conftest_web import client  # noqa: F401  (fixture)
from fastapi.testclient import TestClient

from deca.models import Deca

INEXISTENTE = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"


def test_verificar_sin_sesion_enseña_estado_y_huella(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    r = client.get(f"/v/{d.uuid_url}")
    assert r.status_code == 200
    assert d.numero in r.text and d.hash_pdf in r.text and "Vigente" in r.text
    assert r.headers["cache-control"] == "no-store" and "noindex" in r.headers["x-robots-tag"]
    assert not client.cookies


def test_verificar_no_enseña_datos_de_la_carga(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    texto = client.get(f"/v/{d.uuid_url}").text
    assert d.matricula_tractora not in texto and d.transportista_nif not in texto


def test_verificar_inexistente_o_mal_formado_da_404(client: TestClient) -> None:  # noqa: F811
    assert client.get(f"/v/{INEXISTENTE}").status_code == 404
    assert client.get("/v/no-es-un-uuid").status_code == 404


def test_comprobar_pdf_identico_coincide(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    pdf = client.get(f"/d/{d.uuid_url}.pdf").content
    assert hashlib.sha256(pdf).hexdigest() == d.hash_pdf
    r = client.post(f"/v/{d.uuid_url}", files={"pdf": ("a.pdf", pdf, "application/pdf")})
    assert r.status_code == 200 and "Coincide" in r.text and "No coincide" not in r.text


def test_comprobar_pdf_alterado_no_coincide(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    pdf = client.get(f"/d/{d.uuid_url}.pdf").content
    r = client.post(f"/v/{d.uuid_url}", files={"pdf": ("a.pdf", pdf + b" ", "application/pdf")})
    assert "No coincide" in r.text


def test_comprobar_pdf_enorme_no_coincide(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    r = client.post(f"/v/{d.uuid_url}", files={"pdf": ("a.pdf", b"0" * (5 * 1024 * 1024 + 10), "application/pdf")})
    assert r.status_code == 200 and "No coincide" in r.text


def test_comprobar_inexistente_da_404(client: TestClient) -> None:  # noqa: F811
    r = client.post(f"/v/{INEXISTENTE}", files={"pdf": ("a.pdf", b"%PDF", "application/pdf")})
    assert r.status_code == 404


def test_sustituido_y_anulado_se_distinguen_del_vigente(
    client: TestClient, deca_generado: Callable[..., Deca], conn, settings, usuario_oficina, hacer_form,  # noqa: F811
) -> None:
    from deca.services import decas

    v1 = deca_generado()
    v2 = decas.modificar(conn, settings, v1.id, hacer_form(observaciones="cambio"), "motivo", usuario_oficina)
    viejo = client.get(f"/v/{v1.uuid_url}").text
    assert "Sustituido." in viejo and "versión posterior (la 2)" in viejo and "Vigente." not in viejo
    assert "Vigente." in client.get(f"/v/{v2.uuid_url}").text
    anulado = decas.anular(conn, settings, v2.id, "error", usuario_oficina)
    assert "Anulado." in client.get(f"/v/{anulado.uuid_url}").text

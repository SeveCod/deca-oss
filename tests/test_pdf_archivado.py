"""Oficina descarga el PDF archivado durante la conservación (Req. funcional 11), comprobado con su hash."""

from __future__ import annotations

from collections.abc import Callable

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Deca, Usuario
from deca.services import publicacion


def test_oficina_descarga_el_archivado_aunque_la_url_publica_haya_caducado(
    login: Callable[[str, str], TestClient], settings: Settings,  # noqa: F811
    usuario_oficina: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    deca = deca_generado()
    publicacion.desactivar(settings, deca.uuid_url)
    c = login("ana", "1234")
    assert f"/decas/{deca.id}/archivo.pdf" in c.get(f"/decas/{deca.id}").text
    r = c.get(f"/decas/{deca.id}/archivo.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content == (settings.data_dir / deca.ruta_pdf).read_bytes()  # type: ignore[operator]
    assert r.headers["cache-control"] == "private, no-store"


def test_pdf_alterado_no_se_sirve(
    login: Callable[[str, str], TestClient], settings: Settings,  # noqa: F811
    usuario_oficina: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    deca = deca_generado()
    ruta = settings.data_dir / deca.ruta_pdf  # type: ignore[operator]
    ruta.write_bytes(ruta.read_bytes() + b"%alterado")
    assert login("ana", "1234").get(f"/decas/{deca.id}/archivo.pdf").status_code == 409


def test_sin_fichero_es_404(
    login: Callable[[str, str], TestClient], settings: Settings,  # noqa: F811
    usuario_oficina: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    deca = deca_generado()
    (settings.data_dir / deca.ruta_pdf).unlink()  # type: ignore[operator]  (purgado a los 13 meses)
    assert login("ana", "1234").get(f"/decas/{deca.id}/archivo.pdf").status_code == 404


def test_conductor_no_accede_al_archivado(
    login: Callable[[str, str], TestClient],  # noqa: F811
    conductor_asignado: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    deca = deca_generado()
    c = login("chofer", "2468")
    assert "archivo.pdf" not in c.get(f"/decas/{deca.id}").text
    assert c.get(f"/decas/{deca.id}/archivo.pdf").status_code == 403

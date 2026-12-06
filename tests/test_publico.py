"""Publicación en disco: publicar, desactivar y archivar (la ruta HTTP /d/ la prueba la capa web)."""

from __future__ import annotations

from collections.abc import Callable

from deca.config import Settings
from deca.models import Deca
from deca.services import publicacion


def test_url_publica(settings: Settings) -> None:
    assert publicacion.url_publica(settings, "abc") == "https://deca.test/d/abc.pdf"
    con_barra = settings.model_copy(update={"base_url": "https://deca.test/"})
    assert publicacion.url_publica(con_barra, "abc") == "https://deca.test/d/abc.pdf"


def test_archivo_no_es_legible_por_otros_usuarios(settings: Settings) -> None:
    ruta = publicacion.archivar(settings, "26-00001", 1, b"%PDF-1.4 prueba")
    assert ruta.stat().st_mode & 0o777 == 0o640


def test_publicar_y_desactivar(settings: Settings) -> None:
    ruta = publicacion.publicar(settings, "u-1", b"%PDF-1.4 prueba")
    assert ruta == settings.public_dir / "u-1.pdf"
    assert ruta.read_bytes() == b"%PDF-1.4 prueba"
    assert ruta.stat().st_mode & 0o777 == 0o644
    assert not [p for p in settings.public_dir.iterdir() if p.name.startswith(".tmp")]
    assert publicacion.desactivar(settings, "u-1") is True
    assert not ruta.exists()
    assert publicacion.desactivar(settings, "u-1") is False


def test_archivar(settings: Settings) -> None:
    ruta = publicacion.archivar(settings, "26-00001", 2, b"%PDF")
    assert ruta == settings.pdf_dir / "26-00001-v2.pdf" and ruta.read_bytes() == b"%PDF"


def test_desactivar_conserva_el_archivo(settings: Settings, deca_generado: Callable[..., Deca]) -> None:
    d = deca_generado()
    publico = publicacion.ruta_publica(settings, d.uuid_url)
    assert publico.exists()
    assert publicacion.desactivar(settings, d.uuid_url) is True
    assert not publico.exists()
    assert d.ruta_pdf is not None and (settings.data_dir / d.ruta_pdf).exists()

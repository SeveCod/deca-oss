"""Recogida temporal de fotos originales (medición del tamaño de subida): apagada por defecto, con tope."""

from __future__ import annotations

from deca.config import Settings
from deca.services import captura


def test_apagada_por_defecto_no_guarda_ni_crea_la_carpeta(settings: Settings) -> None:
    assert captura.guardar_originales(settings, [b"foto"]) == 0
    assert not settings.originales_dir.exists()


def test_guarda_hasta_el_tope_y_no_repite_la_misma_foto(settings: Settings) -> None:
    s = settings.model_copy(update={"originales_max": 2})
    assert captura.guardar_originales(s, [b"uno", b"uno", b"dos", b"tres"]) == 2
    assert len(list(s.originales_dir.glob("*.img"))) == 2
    assert captura.guardar_originales(s, [b"cuatro"]) == 0  # ya hay 2: tope alcanzado
    assert len(list(s.originales_dir.glob("*.img"))) == 2


def test_un_fallo_de_disco_no_rompe_la_subida(settings: Settings) -> None:
    s = settings.model_copy(update={"originales_max": 2})
    s.originales_dir.parent.mkdir(parents=True, exist_ok=True)
    s.originales_dir.write_bytes(b"es un fichero, no una carpeta")
    assert captura.guardar_originales(s, [b"uno"]) == 0

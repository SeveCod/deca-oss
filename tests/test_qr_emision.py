"""Cada QR del conductor se identifica por la fecha y hora de emisión (hora de Madrid)."""

from __future__ import annotations

from collections.abc import Callable

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.models import Deca, Usuario
from deca.tiempo import fmt_madrid


def test_emision_junto_al_qr_en_lista_y_detalle(
    login: Callable[[str, str], TestClient],  # noqa: F811
    conductor_asignado: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    deca = deca_generado()
    assert deca.generado_en is not None
    emitido = fmt_madrid(deca.generado_en)  # dd/mm/aaaa HH:MM en Madrid, no UTC
    c = login("chofer", "2468")

    lista = c.get("/conductor").text
    assert f"Emitido {emitido}" in lista

    detalle = c.get(f"/decas/{deca.id}").text
    assert f'<p class="qr-emitido">DeCA {deca.numero} · emitido {emitido}</p>' in detalle

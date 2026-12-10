"""El formulario que lee ``deps.leer_form`` se cierra al acabar la petición: sus ficheros subidos son temporales
(SpooledTemporaryFile) y sin cerrar quedan abiertos hasta que el recolector pase."""
from __future__ import annotations

from collections.abc import Callable

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from deca.models import Usuario


def test_el_formulario_se_cierra_tras_la_peticion(
    login: Callable[[str, str], TestClient], usuario_conductor: Usuario, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    cerrados: list[FormData] = []
    original = FormData.close

    async def close(self: FormData) -> None:
        cerrados.append(self)
        await original(self)

    monkeypatch.setattr(FormData, "close", close)
    c = login("pablo", "5678")
    cerrados.clear()  # el del login no cuenta: lo lee FastAPI, no leer_form
    r = c.post("/decas/nuevo/foto", files=[("fotos", ("", b"", "image/jpeg"))])
    assert r.status_code == 303
    assert cerrados

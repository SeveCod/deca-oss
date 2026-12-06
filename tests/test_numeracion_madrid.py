"""El año del número AA-NNNNN sale de la fecha de Madrid, no de la UTC."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from deca.models import Deca
from deca.services import decas


@pytest.mark.parametrize("instante, prefijo", [
    (datetime(2026, 12, 31, 23, 30, tzinfo=UTC), "27-"),  # Madrid ya es 2027-01-01 00:30
    (datetime(2026, 12, 31, 22, 30, tzinfo=UTC), "26-"),  # Madrid 23:30 del 31-12
])
def test_numero_usa_el_anio_de_madrid(
    monkeypatch: pytest.MonkeyPatch, deca_generado: Callable[..., Deca], instante: datetime, prefijo: str
) -> None:
    monkeypatch.setattr(decas, "ahora_utc", lambda: instante)
    d = deca_generado()
    assert d.numero == f"{prefijo}00001"

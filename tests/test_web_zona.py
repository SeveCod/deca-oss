"""La web presenta las horas en ``ZONA_HORARIA``, como el PDF y el bot (antes, siempre en Europe/Madrid)."""
from __future__ import annotations

from deca.config import Settings
from deca.web.app import create_app


def test_el_filtro_hora_usa_la_zona_configurada(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"zona_horaria": "Atlantic/Canary"}))
    hora = app.state.templates.env.filters["hora"]
    assert hora("2026-07-01T12:00:00+00:00") == "01/07/2026 13:00"  # Canarias, UTC+1 en verano (Madrid: 14:00)

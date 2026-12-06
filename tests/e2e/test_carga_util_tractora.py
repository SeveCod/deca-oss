"""Carga útil por vehículo en Chromium real: al cambiar de tractora en el formulario, app.js pide los avisos de
peso al servidor (la regla es una sola) y la marca de la línea y la de la suma se actualizan sin tocar valores.
Opt-in: ver ``tests/e2e/conftest.py``."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from deca.config import Settings
from deca.models import Cargador, DecaForm, EnvioForm, Usuario
from deca.services import decas, fichas
from e2e.apoyo import RedLenta, sesion

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"peso_max_carga_kg": None})


def test_cambiar_de_tractora_actualiza_los_avisos_de_peso(
    servidor: tuple[str, RedLenta], conn: sqlite3.Connection, usuario_oficina: Usuario, cargador: Cargador,
    settings: Settings,
) -> None:
    base, _ = servidor
    fichas.crear_vehiculo(conn, matricula="CCC", tipo="tractora", carga_util_max_kg="20000")
    fichas.crear_vehiculo(conn, matricula="BBB", tipo="tractora", carga_util_max_kg="33000")
    form = DecaForm(cargador_id=cargador.id, matricula_tractora="CCC", fecha_transporte=date(2026, 10, 5), envios=[
        EnvioForm(origen="Vigo", destino="Castrolán", naturaleza="Maíz", peso_kg=12000),
        EnvioForm(origen="Vigo", destino="Fontelo", naturaleza="Maíz", peso_kg=12000)])
    borrador = decas.crear_borrador(conn, form, usuario_oficina, settings)
    with sync_api.sync_playwright() as p:
        nav, pagina = sesion(p, base, "ana", "1234")
        pagina.goto(f"{base}/decas/{borrador.id}/editar")
        suma = pagina.locator("[data-suma-carga]")
        assert "24000 kg, supera 20000" in suma.inner_text()

        pagina.fill('[name="matricula_tractora"]', "BBB")
        sync_api.expect(suma).to_be_hidden()
        assert suma.inner_text() == ""

        # Vuelve a CCC y sube un peso por encima: aviso en la línea, el valor no cambia
        pagina.fill('[name="matricula_tractora"]', "CCC")
        sync_api.expect(suma).to_be_visible()
        primero = pagina.locator('[name="envio_peso_kg"]').first
        primero.fill("25000")
        primero.dispatch_event("change")
        sync_api.expect(primero).to_have_attribute("data-aviso", "")
        assert primero.input_value() == "25000"
        assert "supera 20000 kg" in pagina.locator("[data-aviso-nota]").first.inner_text()
        nav.close()

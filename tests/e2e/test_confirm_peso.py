"""Una sola regla de peso (Chromium real): el ``confirm`` antes de generar lista lo que el servidor marcó con
``data-aviso`` y no recalcula límites; con «otra magnitud» (art. 6.d) no avisa del peso en ningún sitio.
Opt-in: ver ``tests/e2e/conftest.py``."""

from __future__ import annotations

import io
import sqlite3
from typing import Any

import pytest
from PIL import Image

from deca.config import Settings
from deca.extraccion import CampoExtraido, ExtraccionResult
from deca.models import Cargador, Usuario
from deca.services import captura
from e2e.apoyo import RedLenta, sesion

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"openrouter_api_key": "sk-falsa", "peso_max_carga_kg": 20000.0})


def _borrador_leido(conn: sqlite3.Connection, settings: Settings, usuario: Usuario,
                    monkeypatch: pytest.MonkeyPatch) -> int:
    """Borrador creado de una foto con 24 500 kg leídos (más que el máximo de 20 000)."""
    alta = lambda v: CampoExtraido(valor=v, confianza="alta")  # noqa: E731
    baja = CampoExtraido(valor=None, confianza="baja")
    lectura = ExtraccionResult(origen=alta("Puerto de Vigo"), destino=alta("Castrolán"), naturaleza=alta("Maíz"),
                               peso_kg=alta("24500"), cargador_texto=baja, fecha=baja, modelo="falso")
    monkeypatch.setattr("deca.services.captura.extraer_campos", lambda *a, **k: lectura)
    foto = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(foto, "JPEG")
    return captura.crear_borrador_desde_fotos(conn, settings, usuario, [foto.getvalue()]).borrador.id


def _confirms_al_generar(pagina: Any, url: str) -> list[str]:
    """Abre el formulario, pulsa «Generar DeCA» y devuelve los textos de los ``confirm`` (cancelados)."""
    mensajes: list[str] = []

    def cancelar(dialogo: Any) -> None:
        mensajes.append(dialogo.message)
        dialogo.dismiss()

    pagina.on("dialog", cancelar)
    pagina.goto(url)
    pagina.wait_for_load_state("networkidle")
    # Sin cargador elegido el navegador frena el envío antes del submit: aquí se prueba el confirm, no eso
    pagina.evaluate("document.querySelector('form.formulario-deca').noValidate = true")
    pagina.click('button[formaction$="/generar"]')
    pagina.wait_for_timeout(500)
    pagina.remove_listener("dialog", cancelar)
    return mensajes


def test_el_confirm_lista_el_aviso_del_servidor_y_otra_magnitud_no_avisa(
    servidor: tuple[str, RedLenta], conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    cargador: Cargador, monkeypatch: pytest.MonkeyPatch,
) -> None:
    base, _ = servidor
    deca_id = _borrador_leido(conn, settings, usuario_oficina, monkeypatch)
    with sync_api.sync_playwright() as p:
        nav, pagina = sesion(p, base, "ana", "1234")
        editar = f"{base}/decas/{deca_id}/editar"

        mensajes = _confirms_al_generar(pagina, editar)
        assert len(mensajes) == 1 and "Peso (kg): supera 20000 kg de carga útil" in mensajes[0], mensajes

        # Otra magnitud en la línea: el servidor no marca el peso, así que el confirm tampoco lo menciona
        conn.execute("UPDATE envios SET magnitud_alternativa = '2 contenedores' WHERE deca_id = ?", (deca_id,))
        conn.commit()
        mensajes = _confirms_al_generar(pagina, editar)
        assert not any("Peso" in m or "kg" in m for m in mensajes), mensajes
        nav.close()

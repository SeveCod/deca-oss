"""Ejemplar del cargador (art. 8): enlace privado por cargador con sus DeCA y el PDF archivado (esquema v8)."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable
from typing import Any

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Cargador, Deca, DecaForm, Usuario
from deca.services import decas, fichas, publicacion
from deca.web.app import FiltroRutasSecretas


def _otro(conn: sqlite3.Connection) -> Cargador:
    return fichas.crear_cargador(conn, razon_social="Otra S.L.", nif="B00000026", domicilio="Castrolán")


def test_renovar_y_revocar(conn: sqlite3.Connection, cargador: Cargador) -> None:
    assert cargador.enlace_token is None
    t1 = fichas.renovar_enlace_cargador(conn, cargador.id)
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", t1)
    assert fichas.cargador_por_enlace(conn, t1).id == cargador.id  # type: ignore[union-attr]
    assert fichas.cargador_por_enlace(conn, "corto") is None
    t2 = fichas.renovar_enlace_cargador(conn, cargador.id)
    assert t2 != t1 and fichas.cargador_por_enlace(conn, t1) is None
    fichas.revocar_enlace_cargador(conn, cargador.id)
    assert fichas.cargador_por_enlace(conn, t2) is None
    # Un cargador de baja no tiene enlace válido
    t3 = fichas.renovar_enlace_cargador(conn, cargador.id)
    fichas.baja_cargador(conn, cargador.id)
    assert fichas.cargador_por_enlace(conn, t3) is None


def test_pagina_lista_solo_sus_decas_generados_y_descarga_el_archivado(
    client: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,  # noqa: F811
    cargador: Cargador, hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    propio = deca_generado()
    borrador = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    ajeno = deca_generado(cargador_id=_otro(conn).id)
    token = fichas.renovar_enlace_cargador(conn, cargador.id)

    r = client.get(f"/c/{token}")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store" and "noindex" in r.headers["x-robots-tag"]
    assert r.headers["referrer-policy"] == "no-referrer"
    assert cargador.razon_social in r.text and propio.numero in r.text
    assert f"/c/{token}/{propio.id}.pdf" in r.text
    assert borrador.numero not in r.text and ajeno.numero not in r.text

    pdf = client.get(f"/c/{token}/{propio.id}.pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["cache-control"] == "no-store" and pdf.content.startswith(b"%PDF")

    # La URL pública del QR caduca a los 7 días; el ejemplar del cargador sigue disponible
    publicacion.desactivar(settings, propio.uuid_url)
    assert client.get(f"/c/{token}/{propio.id}.pdf").status_code == 200

    # Ni DeCA ajenos ni borradores, ni tokens mal formados o revocados
    assert client.get(f"/c/{token}/{ajeno.id}.pdf").status_code == 404
    assert client.get(f"/c/{token}/{borrador.id}.pdf").status_code == 404
    assert client.get("/c/corto").status_code == 404
    fichas.revocar_enlace_cargador(conn, cargador.id)
    assert client.get(f"/c/{token}").status_code == 404
    assert client.get(f"/c/{token}/{propio.id}.pdf").status_code == 404


def test_version_sustituida_sigue_en_la_lista(
    client: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,  # noqa: F811
    cargador: Cargador, hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    v1 = deca_generado()
    v2 = decas.modificar(conn, settings, v1.id, hacer_form(observaciones="Corregido"), "errata", usuario_oficina)
    token = fichas.renovar_enlace_cargador(conn, cargador.id)
    html = client.get(f"/c/{token}").text
    assert f"/c/{token}/{v1.id}.pdf" in html and f"/c/{token}/{v2.id}.pdf" in html
    assert "Sustituido" in html


def test_oficina_crea_renueva_y_revoca_desde_la_ficha(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, usuario_conductor: Usuario, cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    html = c.get(f"/cargadores/{cargador.id}/editar").text
    assert f'action="/cargadores/{cargador.id}/enlace"' in html and "/c/" not in html
    assert c.post(f"/cargadores/{cargador.id}/enlace").status_code == 303
    token = fichas.obtener_cargador(conn, cargador.id).enlace_token
    assert token and f"https://deca.test/c/{token}" in c.get(f"/cargadores/{cargador.id}/editar").text
    assert c.post(f"/cargadores/{cargador.id}/enlace/revocar").status_code == 303
    assert fichas.obtener_cargador(conn, cargador.id).enlace_token is None

    conductor = login("pablo", "5678")
    r = conductor.post(f"/cargadores/{cargador.id}/enlace")
    assert r.status_code in (303, 403) and fichas.obtener_cargador(conn, cargador.id).enlace_token is None


def test_access_log_tapa_el_token() -> None:
    filtro = FiltroRutasSecretas()
    token = "A" * 32
    args: tuple[Any, ...] = ("127.0.0.1:5000", "GET", f"/c/{token}/7.pdf", "1.1", 200)
    registro = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)
    filtro.filter(registro)
    assert token not in registro.getMessage() and "/c/***/7.pdf" in registro.getMessage()


def test_access_log_tapa_los_valores_de_la_query() -> None:
    """El filtro del listado viaja por GET (``/decas?matricula=…``): la matrícula no va al log de accesos."""
    filtro = FiltroRutasSecretas()
    args: tuple[Any, ...] = ("127.0.0.1:5000", "GET", "/decas?matricula=0000AAA&desde=2026-12-01&estado=", "1.1", 200)
    registro = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)
    filtro.filter(registro)
    mensaje = registro.getMessage()
    assert "0000AAA" not in mensaje and "2026-12-01" not in mensaje
    assert "/decas?matricula=***&desde=***&estado=***" in mensaje


def test_el_enlace_del_cargador_no_sirve_lo_purgado(
    client: TestClient, conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    cargador: Cargador, deca_generado: Callable[..., Deca],
) -> None:
    """Pasado el plazo de conservación el PDF se borra: el enlace deja de listarlo y de servirlo."""
    from datetime import UTC, datetime

    from deca.services import tareas

    d = deca_generado()
    token = fichas.renovar_enlace_cargador(conn, cargador.id)
    conn.execute("UPDATE decas SET estado = 'entregado', url_activa = 0, finalizado_en = '2020-01-01T00:00:00Z'"
                 " WHERE id = ?", (d.id,))
    assert tareas.tarea_diaria(conn, settings, datetime(2026, 12, 10, tzinfo=UTC))["purgados"] == 1
    assert client.get(f"/c/{token}/{d.id}.pdf").status_code == 404
    assert f"/c/{token}/{d.id}.pdf" not in client.get(f"/c/{token}").text

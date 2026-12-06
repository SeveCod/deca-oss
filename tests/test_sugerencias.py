"""Sugerencias de origen y destino (``decas.sugerencias_lugares``) y sus ``<datalist>`` en el formulario."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable

from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Deca, DecaForm, EnvioForm, Usuario
from deca.services import decas


def _envio(origen: str, destino: str = "Polígono de A Granxa, O Porriño") -> list[EnvioForm]:
    return [EnvioForm(origen=origen, destino=destino, naturaleza="Soja a granel", peso_kg=24500)]


def _fechar(conn: sqlite3.Connection, d: Deca, generado_en: str) -> None:
    """``generado_en`` va a segundos: se fija a mano para que el orden «más reciente» sea determinista."""
    conn.execute("UPDATE decas SET generado_en = ? WHERE id = ?", (generado_en, d.id))
    conn.commit()


def _escenario(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    """Dos DeCA con el mismo origen (distinta grafía), uno con otro origen, un borrador y un anulado."""
    _fechar(conn, deca_generado(envios=_envio("Puerto de Vigo")), "2026-10-01T08:00:00Z")
    _fechar(conn, deca_generado(envios=_envio("PUERTO DE VIGO")), "2026-10-01T09:00:00Z")
    _fechar(conn, deca_generado(envios=_envio("Puerto de Ríomar", destino="Fontelo")), "2026-10-01T10:00:00Z")
    decas.crear_borrador(conn, hacer_form(envios=_envio("Origen del borrador")), usuario_oficina, settings)
    anulado = deca_generado(envios=_envio("Origen del anulado", destino="Destino del anulado"))
    decas.anular(conn, settings, anulado.id, "Error de prueba", usuario_oficina)


def test_origen_confirmado_una_vez_con_la_grafia_mas_reciente(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    _escenario(conn, settings, usuario_oficina, hacer_form, deca_generado)
    origenes, destinos = decas.sugerencias_lugares(conn)
    # Frecuencia primero (2 frente a 1) aunque Ríomar sea el más reciente
    assert origenes == ["PUERTO DE VIGO", "Puerto de Ríomar"]
    assert "Origen del borrador" not in origenes and "Origen del anulado" not in origenes
    assert destinos == ["Polígono de A Granxa, O Porriño", "Fontelo"]


def test_a_igual_frecuencia_gana_el_mas_reciente_y_limite(
    conn: sqlite3.Connection, deca_generado: Callable[..., Deca],
) -> None:
    _fechar(conn, deca_generado(envios=_envio("Ferrol")), "2026-10-01T07:00:00Z")
    _fechar(conn, deca_generado(envios=_envio("Ríomar")), "2026-10-01T11:00:00Z")
    _fechar(conn, deca_generado(envios=_envio("Vigo")), "2026-10-01T09:00:00Z")
    assert decas.sugerencias_lugares(conn)[0] == ["Ríomar", "Vigo", "Ferrol"]
    assert decas.sugerencias_lugares(conn, limite=2)[0] == ["Ríomar", "Vigo"]


def test_espacios_sobrantes_agrupan_y_se_recortan(
    conn: sqlite3.Connection, deca_generado: Callable[..., Deca],
) -> None:
    a = deca_generado(envios=_envio("Vigo"))
    b = deca_generado(envios=_envio("Vigo"))
    _fechar(conn, a, "2026-10-01T08:00:00Z")
    _fechar(conn, b, "2026-10-01T09:00:00Z")
    # Se fuerza el valor en BD por si alguna capa superior ya recortase
    conn.execute("UPDATE envios SET origen = '  vigo  ' WHERE deca_id = ?", (b.id,))
    conn.execute("UPDATE envios SET destino = '   ' WHERE deca_id = ?", (b.id,))
    conn.commit()
    origenes, destinos = decas.sugerencias_lugares(conn)
    assert origenes == ["vigo"]
    assert "" not in destinos and all(d.strip() for d in destinos)


def test_versiones_de_un_mismo_deca_no_inflan_la_frecuencia(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    _fechar(conn, deca_generado(envios=_envio("Vigo")), "2026-10-01T08:00:00Z")
    _fechar(conn, deca_generado(envios=_envio("Vigo")), "2026-10-01T08:30:00Z")
    ferrol = deca_generado(envios=_envio("Ferrol"))
    v2 = decas.modificar(conn, settings, ferrol.id, hacer_form(envios=_envio("Ferrol")), "Cambio 1", usuario_oficina)
    decas.modificar(conn, settings, v2.id, hacer_form(envios=_envio("Ferrol")), "Cambio 2", usuario_oficina)
    # Ferrol tiene 3 filas (sustituido, sustituido, generado) pero es un solo DeCA: Vigo (2) va delante
    assert decas.sugerencias_lugares(conn)[0] == ["Vigo", "Ferrol"]


def test_formulario_lleva_los_datalist_y_los_inputs_list(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    _escenario(conn, settings, usuario_oficina, hacer_form, deca_generado)
    borrador = decas.crear_borrador(conn, hacer_form(envios=_envio("Nuevo origen")), usuario_oficina, settings)
    c = login("ana", "1234")
    r = c.get(f"/decas/{borrador.id}/editar")
    assert r.status_code == 200
    html = r.text
    assert html.count('<datalist id="lista-origenes">') == 1
    assert html.count('<datalist id="lista-destinos">') == 1
    lista = re.search(r'<datalist id="lista-origenes">(.*?)</datalist>', html, re.DOTALL)
    assert lista is not None
    assert '<option value="PUERTO DE VIGO">' in lista.group(1)
    assert "Origen del borrador" not in lista.group(1) and "Origen del anulado" not in lista.group(1)
    assert re.search(r'<input name="envio_origen" value="Nuevo origen" list="lista-origenes"', html)
    assert re.search(r'<input name="envio_destino" value="[^"]*" list="lista-destinos"', html)
    # El valor precargado del borrador no cambia: el datalist solo sugiere
    assert 'value="Nuevo origen"' in html


def test_formulario_modificar_lleva_los_datalist(
    conn: sqlite3.Connection, deca_generado: Callable[..., Deca],
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    d = deca_generado(envios=_envio("Puerto de Vigo"))
    c = login("ana", "1234")
    html = c.get(f"/decas/{d.id}/modificar").text
    assert '<datalist id="lista-origenes">' in html and '<option value="Puerto de Vigo">' in html
    # Re-render tras error de validación (sin motivo): siguen las sugerencias
    r = c.post(f"/decas/{d.id}/modificar", data={"fecha_transporte": "2026-10-05"})
    assert r.status_code == 422
    assert '<datalist id="lista-destinos">' in r.text
    assert '<option value="Polígono de A Granxa, O Porriño">' in r.text


# ------------------------------------------- lista fija de destinos (CSV del sistema de gestión en DATA_DIR)


def _csv(settings: Settings, contenido: str) -> None:
    settings.destinos_sugeridos_path.write_text(contenido, encoding="utf-8")


def test_lista_fija_va_detras_de_los_usados_y_sin_repetirlos(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    deca_generado(envios=_envio("Vigo", destino="Fontelo"))
    _csv(settings, 'destino\n"GANADERÍA EJEMPLO, C.B. NAVE 2, LUGAR X , 10 - VILAFRÍA - LUGO"\n  fontelo  \n\n'
                   '"GANADERÍA EJEMPLO, C.B. NAVE 2, LUGAR X , 10 - VILAFRÍA - LUGO"\nCastrolán\n')
    origenes, destinos = decas.sugerencias_lugares(conn, fichero_destinos=settings.destinos_sugeridos_path)
    # Los usados en DeCA primero; de la lista, sin vacíos ni repetidos (sin distinguir mayúsculas ni espacios)
    assert destinos == ["Fontelo", "GANADERÍA EJEMPLO, C.B. NAVE 2, LUGAR X , 10 - VILAFRÍA - LUGO", "Castrolán"]
    # La lista fija es solo de destinos
    assert origenes == ["Vigo"]


def test_lista_fija_ausente_o_sin_cabecera_no_rompe_nada(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    deca_generado(envios=_envio("Vigo", destino="Fontelo"))
    assert not settings.destinos_sugeridos_path.exists()
    assert decas.sugerencias_lugares(conn, fichero_destinos=settings.destinos_sugeridos_path)[1] == ["Fontelo"]
    _csv(settings, "nombre;direccion\nX;Y\n")
    assert decas.sugerencias_lugares(conn, fichero_destinos=settings.destinos_sugeridos_path)[1] == ["Fontelo"]


def test_lista_fija_admite_bom(conn: sqlite3.Connection, settings: Settings) -> None:
    settings.destinos_sugeridos_path.write_text("destino\nCastrolán\n", encoding="utf-8-sig")
    assert decas.sugerencias_lugares(conn, fichero_destinos=settings.destinos_sugeridos_path)[1] == ["Castrolán"]


def test_formulario_ofrece_la_lista_fija_en_el_destino(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm],
    login: Callable[[str, str], TestClient],  # noqa: F811
) -> None:
    _csv(settings, 'destino\n"AVIEJEMPLO FONTELO, S.L., NAVE 1 - SILO 2 - LUGAR EJEMPLO"\n')
    borrador = decas.crear_borrador(conn, hacer_form(envios=_envio("Vigo")), usuario_oficina, settings)
    html = login("ana", "1234").get(f"/decas/{borrador.id}/editar").text
    lista = re.search(r'<datalist id="lista-destinos">(.*?)</datalist>', html, re.DOTALL)
    assert lista is not None
    assert '<option value="AVIEJEMPLO FONTELO, S.L., NAVE 1 - SILO 2 - LUGAR EJEMPLO">' in lista.group(1)
    origenes = re.search(r'<datalist id="lista-origenes">(.*?)</datalist>', html, re.DOTALL)
    assert origenes is not None and "AVIEJEMPLO" not in origenes.group(1)

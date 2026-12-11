"""Cada dato del art. 6 ausente impide generar: mensaje claro, sin PDF y sin fila «generado»."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from deca.config import PLACEHOLDER, Settings
from deca.models import DecaForm, EnvioForm, Usuario
from deca.services import decas, fichas

ENVIO_OK = {"origen": "Puerto de Vigo", "destino": "O Porriño", "naturaleza": "Pescado", "peso_kg": 1000}


def _sin_ficheros(settings: Settings) -> bool:
    return not any(settings.pdf_dir.iterdir()) and not any(settings.public_dir.iterdir())


def _intentar(conn: sqlite3.Connection, settings: Settings, usuario: Usuario, form: DecaForm) -> list[str]:
    borrador = decas.crear_borrador(conn, form, usuario, settings)
    with pytest.raises(decas.ValidacionError) as exc:
        decas.generar(conn, settings, borrador.id, usuario)
    fila = conn.execute(
        "SELECT estado, numero, ruta_pdf, url_activa FROM decas WHERE id = ?", (borrador.id,)
    ).fetchone()
    assert fila["estado"] == "borrador" and fila["numero"].startswith("BORRADOR-")
    assert fila["ruta_pdf"] is None and fila["url_activa"] == 0
    assert conn.execute("SELECT COUNT(*) FROM decas WHERE estado = 'generado'").fetchone()[0] == 0
    assert _sin_ficheros(settings)
    return exc.value.errores


@pytest.mark.parametrize(
    ("cambios", "mensaje"),
    [
        ({"matricula_tractora": ""}, "matrícula"),
        ({"envios": []}, "al menos un envío"),
        ({"envios": [EnvioForm(**{**ENVIO_OK, "origen": " "})]}, "origen"),
        ({"envios": [EnvioForm(**{**ENVIO_OK, "destino": ""})]}, "destino"),
        ({"envios": [EnvioForm(**{**ENVIO_OK, "naturaleza": ""})]}, "naturaleza"),
        ({"envios": [EnvioForm(**{**ENVIO_OK, "peso_kg": None})]}, "peso"),
        ({"envios": [EnvioForm(**{**ENVIO_OK, "peso_kg": 0})]}, "peso"),
        ({"envios": [EnvioForm(**ENVIO_OK), EnvioForm(**{**ENVIO_OK, "destino": ""})]}, "Envío 2"),
    ],
)
def test_falta_dato_del_deca(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], cambios: dict[str, Any], mensaje: str,
) -> None:
    errores = _intentar(conn, settings, usuario_oficina, hacer_form(**cambios))
    assert any(mensaje in e for e in errores), errores


def test_magnitud_alternativa_sustituye_al_peso(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm]
) -> None:
    envio = EnvioForm(**{**ENVIO_OK, "peso_kg": None, "magnitud_alternativa": "2 contenedores de 40'"})
    form = hacer_form(envios=[envio])
    b = decas.crear_borrador(conn, form, usuario_oficina, settings)
    assert decas.generar(conn, settings, b.id, usuario_oficina).estado == "generado"


@pytest.mark.parametrize(
    ("campo", "mensaje"),
    [("razon_social", "razón social del cargador"), ("nif", "NIF del cargador"),
     ("domicilio", "domicilio del cargador")],
)
def test_falta_dato_del_cargador(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], cargador, campo: str, mensaje: str,  # type: ignore[no-untyped-def]
) -> None:
    # La ficha exige los tres datos; se fuerza el hueco en BD para probar la barrera del art. 6.
    conn.execute(f"UPDATE cargadores SET {campo} = '' WHERE id = ?", (cargador.id,))
    errores = _intentar(conn, settings, usuario_oficina, hacer_form())
    assert any(mensaje in e for e in errores), errores


@pytest.mark.parametrize(
    ("campo", "mensaje"),
    [("empresa_razon_social", "Falta la razón social del transportista en la configuración"),
     ("empresa_nif", "Falta el NIF del transportista en la configuración"),
     ("empresa_domicilio", "Falta el domicilio del transportista en la configuración")],
)
def test_transportista_pendiente_en_configuracion(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], campo: str, mensaje: str,
) -> None:
    pendiente = settings.model_copy(update={campo: PLACEHOLDER})
    assert pendiente.empresa_completa is False
    errores = _intentar(conn, pendiente, usuario_oficina, hacer_form())
    assert mensaje in errores


def test_validar_art6_ok(conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
                         hacer_form: Callable[..., DecaForm]) -> None:
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    deca, envios, cargador = decas.obtener(conn, b.id)
    assert decas.validar_art6(deca, envios, cargador) == []


def test_form_normaliza_matriculas_y_peso(hacer_form: Callable[..., DecaForm]) -> None:
    f = hacer_form(matricula_tractora=" 1234-klm ", matricula_semirremolque="  ", observaciones="  ")
    assert f.matricula_tractora == "1234KLM"
    assert f.matricula_semirremolque is None and f.observaciones is None
    assert EnvioForm(peso_kg="24.500,5").peso_kg == 24500.5
    assert EnvioForm(peso_kg="").peso_kg is None


@pytest.mark.parametrize("texto, kg", [
    ("24.500", 24500.0), ("1.234.567", 1234567.0), ("24.500,5", 24500.5), ("24500,5", 24500.5),
    ("24500.5", 24500.5), ("24500", 24500.0), ("0.5", 0.5), ("24.5", 24.5), (" 3.000 ", 3000.0),
])
def test_peso_con_punto_de_miles_se_lee_en_kg(texto: str, kg: float) -> None:
    """«24.500» en un albarán español son veinticuatro mil quinientos kilos, no 24,5."""
    from deca.models import EnvioForm

    assert EnvioForm(origen="a", destino="b", naturaleza="c", peso_kg=texto).peso_kg == kg


def test_validar_art6_sin_cargador_no_juzga_el_cargador(conn: sqlite3.Connection, settings: Settings,
                                                         usuario_oficina: Usuario, hacer_form) -> None:  # type: ignore[no-untyped-def]
    """La revisión de un formulario ilegible no sabe el cargador elegido: sin él no se dan sus errores, pero sí
    los demás (antes se filtraban buscando «cargador» y «fecha» en el texto del mensaje)."""
    borrador = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    deca = borrador.model_copy(update={"matricula_tractora": ""})
    cargador_malo = fichas.obtener_cargador(conn, deca.cargador_id).model_copy(
        update={"razon_social": "", "domicilio": "Calle → 1"})
    con = decas.validar_art6(deca, [], cargador_malo)
    sin = decas.validar_art6(deca, [], None)
    assert any("cargador" in e for e in con) and not any("cargador" in e.lower() for e in sin)
    assert "Falta la matrícula del vehículo (tractora)" in sin and "El DeCA necesita al menos un envío" in sin


def test_el_domicilio_del_transportista_vacio_no_impide_emitir(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm],
) -> None:
    """Art. 6 b) solo pide razón social y NIF del transportista (LEGAL.md): vacío vale; solo ``PENDIENTE`` (sin
    configurar) impide emitir. El asistente lo pide igualmente porque lo normal es ponerlo."""
    sin_domicilio = settings.model_copy(update={"empresa_domicilio": ""})
    assert sin_domicilio.empresa_completa
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, sin_domicilio)
    deca, envios, cargador = decas.obtener(conn, b.id)
    assert decas.validar_art6(deca, envios, cargador) == []

"""El cargador de un DeCA emitido se congela con los datos que llevó su PDF (art. 6 a): editar después la ficha
no cambia lo que la app muestra ni lo que exporta de ese DeCA. Los borradores siguen la ficha viva."""

from __future__ import annotations

import io
import sqlite3
from collections.abc import Callable
from datetime import date

from pypdf import PdfReader

from deca.config import Settings
from deca.models import Cargador, Deca, DecaForm, Usuario
from deca.services import decas, exportacion, fichas

NUEVA = {"razon_social": "Otra Razón Social S.L.", "nif": "B00000000", "domicilio": "Calle Nueva 1, 00000 Ejemplo"}


def _texto_pdf(settings: Settings, d: Deca) -> str:
    assert d.ruta_pdf is not None
    pdf = (settings.data_dir / d.ruta_pdf).read_bytes()
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


def test_editar_la_ficha_no_cambia_un_deca_emitido(
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()
    fichas.actualizar_cargador(conn, cargador.id, **NUEVA)

    _, _, visto = decas.obtener(conn, d.id)  # lo usan el detalle web y los avisos de Telegram
    assert (visto.razon_social, visto.nif, visto.domicilio) == (
        cargador.razon_social, cargador.nif, cargador.domicilio)
    assert cargador.nif in _texto_pdf(settings, d)

    fila = exportacion.viajes(conn, date(2026, 10, 1), date(2026, 10, 31))["decas"][0]
    assert (fila["cargador"], fila["cargador_nif"]) == (cargador.razon_social, cargador.nif)


def test_modificar_congela_la_ficha_del_momento(
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    d = deca_generado()
    fichas.actualizar_cargador(conn, cargador.id, **NUEVA)
    v2 = decas.modificar(conn, settings, d.id, hacer_form(), "Cambio de razón social", usuario_oficina)
    fichas.actualizar_cargador(conn, cargador.id, razon_social="Tercera S.A.", nif="A00000000")

    _, _, visto = decas.obtener(conn, v2.id)
    assert (visto.razon_social, visto.nif) == (NUEVA["razon_social"], NUEVA["nif"])
    assert NUEVA["nif"] in _texto_pdf(settings, v2)
    _, _, v1 = decas.obtener(conn, d.id)
    assert v1.nif == cargador.nif


def test_el_borrador_sigue_la_ficha(
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm],
) -> None:
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    fichas.actualizar_cargador(conn, cargador.id, **NUEVA)
    _, _, visto = decas.obtener(conn, b.id)
    assert visto.nif == NUEVA["nif"]

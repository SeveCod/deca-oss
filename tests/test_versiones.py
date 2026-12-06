"""Modificación = versión nueva generada; la anterior queda «sustituido» y se conserva."""

from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable

import pytest
from pypdf import PdfReader

from deca.config import Settings
from deca.models import Deca, DecaForm, EnvioForm, Usuario
from deca.services import decas, publicacion


def _texto(pdf: bytes) -> str:
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


@pytest.mark.parametrize("en_ruta", [False, True])
def test_modificar_crea_version_2(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm], en_ruta: bool,
) -> None:
    v1 = deca_generado()
    if en_ruta:
        v1 = decas.marcar_en_ruta(conn, v1.id, usuario_oficina)
    form = hacer_form(matricula_tractora="7777 AAA", envios=[
        EnvioForm(origen="Puerto de Vigo", destino="Ourense", naturaleza="Palés de conservas", peso_kg=12000),
    ])
    v2 = decas.modificar(conn, settings, v1.id, form, "Avería: cambio de tractora", usuario_oficina)

    assert v2.numero == v1.numero and v2.version == 2 and v2.uuid_url != v1.uuid_url
    assert v2.estado == v1.estado and v2.sustituye_a == v1.id and v2.url_activa
    assert v2.motivo_cambio == "Avería: cambio de tractora" and v2.matricula_tractora == "7777AAA"
    assert v2.creado_en == v1.creado_en and v2.modificado_en >= v1.modificado_en
    antigua = decas.obtener(conn, v1.id)[0]
    assert antigua.estado == "sustituido" and antigua.sustituido_por == v2.id and not antigua.url_activa
    assert antigua.matricula_tractora == "1234KLM"  # la fila antigua no se reescribe
    assert [d.version for d in decas.versiones(conn, v1.numero)] == [1, 2]

    # Ambos PDF en archivo; solo la URL nueva publicada.
    assert (settings.pdf_dir / f"{v1.numero}-v1.pdf").exists()
    assert (settings.pdf_dir / f"{v1.numero}-v2.pdf").exists()
    assert not publicacion.ruta_publica(settings, v1.uuid_url).exists()
    assert publicacion.ruta_publica(settings, v2.uuid_url).exists()

    texto = _texto((settings.pdf_dir / f"{v1.numero}-v2.pdf").read_bytes())
    assert "Sustituye a la versión 1" in texto and "Motivo: Avería: cambio de tractora" in texto
    assert "7777AAA" in texto and "Ourense" in texto and f"{v1.numero} · Versión 2" in texto
    meta = PdfReader(settings.pdf_dir / f"{v1.numero}-v2.pdf").metadata
    assert meta is not None and meta.title == f"DeCA {v1.numero} v2"

    fila = conn.execute("SELECT antes_json, despues_json FROM auditoria WHERE deca_id = ? AND accion = 'modificar'",
                        (v2.id,)).fetchone()
    antes, despues = json.loads(fila["antes_json"]), json.loads(fila["despues_json"])
    assert antes["matricula_tractora"] == "1234KLM" and antes["version"] == 1
    assert despues["matricula_tractora"] == "7777AAA" and despues["version"] == 2
    assert despues["envios"][0]["destino"] == "Ourense"
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE deca_id = ? AND accion = 'sustituido'",
                        (v1.id,)).fetchone()[0] == 1


def test_modificar_dos_veces(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    v1 = deca_generado()
    v2 = decas.modificar(conn, settings, v1.id, hacer_form(observaciones="a"), "uno", usuario_oficina)
    with pytest.raises(decas.TransicionInvalida):
        decas.modificar(conn, settings, v1.id, hacer_form(), "sobre la sustituida", usuario_oficina)
    v3 = decas.modificar(conn, settings, v2.id, hacer_form(observaciones="b"), "dos", usuario_oficina)
    assert v3.version == 3 and v3.sustituye_a == v2.id
    activas = conn.execute("SELECT COUNT(*) FROM decas WHERE numero = ? AND url_activa = 1", (v1.numero,)).fetchone()[0]
    assert activas == 1
    assert sorted(p.name for p in settings.public_dir.iterdir()) == [f"{v3.uuid_url}.pdf"]


def test_modificar_invalido_no_deja_nada(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    v1 = deca_generado()
    with pytest.raises(decas.ValidacionError):
        decas.modificar(conn, settings, v1.id, hacer_form(envios=[]), "sin envíos", usuario_oficina)
    with pytest.raises(decas.ValidacionError):
        decas.modificar(conn, settings, v1.id, hacer_form(), "   ", usuario_oficina)
    assert decas.obtener(conn, v1.id)[0].estado == "generado"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 1
    assert len(list(settings.pdf_dir.iterdir())) == 1
    assert publicacion.ruta_publica(settings, v1.uuid_url).exists()

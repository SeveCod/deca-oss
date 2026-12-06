"""Ciclo de vida: borrador → generado → en_ruta → entregado; transiciones ilegales; anulación."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest

from deca.config import Settings
from deca.models import Deca, DecaForm, Usuario
from deca.services import decas, publicacion


def _acciones(conn: sqlite3.Connection, deca_id: int) -> list[str]:
    return [r[0] for r in conn.execute("SELECT accion FROM auditoria WHERE deca_id = ? ORDER BY id", (deca_id,))]


def test_ciclo_completo(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    usuario_conductor: Usuario, hacer_form: Callable[..., DecaForm], entregar: Callable[[int], Deca],
) -> None:
    b = decas.crear_borrador(conn, hacer_form(conductor_id=usuario_conductor.id), usuario_oficina, settings)
    assert b.estado == "borrador" and not b.tiene_numero and not b.url_activa
    b2 = decas.actualizar_borrador(conn, b.id, hacer_form(observaciones="Cambio en borrador",
                                                           conductor_id=usuario_conductor.id), usuario_oficina)
    assert b2.observaciones == "Cambio en borrador" and b2.id == b.id
    g = decas.generar(conn, settings, b.id, usuario_oficina)
    assert g.estado == "generado"
    r = decas.marcar_en_ruta(conn, b.id, usuario_conductor)
    assert r.estado == "en_ruta" and r.en_ruta_en is not None and r.en_ruta_en >= g.generado_en
    e = entregar(b.id)
    assert e.estado == "entregado" and e.finalizado_en is not None
    assert not e.url_activa  # la entrega automática retira la URL pública en el acto
    assert _acciones(conn, b.id) == ["crear_borrador", "actualizar_borrador", "generar", "en_ruta",
                                     "entrega_automatica"]


def test_conductor_crea_borrador_y_queda_asignado(
    conn: sqlite3.Connection, settings: Settings, usuario_conductor: Usuario, hacer_form: Callable[..., DecaForm]
) -> None:
    b = decas.crear_borrador(conn, hacer_form(conductor_id=None), usuario_conductor, settings)
    assert b.conductor_id == usuario_conductor.id and b.creado_por == usuario_conductor.id


def test_entregado_directo_desde_generado(deca_generado: Callable[..., Deca],
                                          entregar: Callable[[int], Deca]) -> None:
    d = deca_generado()
    assert entregar(d.id).estado == "entregado"


def test_transiciones_ilegales(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca], entregar: Callable[[int], Deca],
) -> None:
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    with pytest.raises(decas.TransicionInvalida):
        decas.marcar_en_ruta(conn, b.id, usuario_oficina)  # sin generar no hay en_ruta (1º.2)
    with pytest.raises(decas.TransicionInvalida):
        decas.modificar(conn, settings, b.id, hacer_form(), "motivo", usuario_oficina)

    d = deca_generado()
    with pytest.raises(decas.TransicionInvalida):
        decas.generar(conn, settings, d.id, usuario_oficina)
    with pytest.raises(decas.TransicionInvalida):
        decas.actualizar_borrador(conn, d.id, hacer_form(), usuario_oficina)
    entregar(d.id)
    for op in (
        lambda: decas.marcar_en_ruta(conn, d.id, usuario_oficina),
        lambda: decas.anular(conn, settings, d.id, "tarde", usuario_oficina),
        lambda: decas.modificar(conn, settings, d.id, hacer_form(), "tarde", usuario_oficina),
    ):
        with pytest.raises(decas.TransicionInvalida):
            op()
    assert decas.obtener(conn, d.id)[0].estado == "entregado"


def test_no_encontrado(conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario) -> None:
    with pytest.raises(decas.NoEncontrado):
        decas.obtener(conn, 12345)
    with pytest.raises(decas.NoEncontrado):
        decas.generar(conn, settings, 12345, usuario_oficina)


def test_anular_deja_rastro_y_no_borra(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, deca_generado: Callable[..., Deca],
    hacer_form: Callable[..., DecaForm],
) -> None:
    d = deca_generado()
    with pytest.raises(decas.ValidacionError):
        decas.anular(conn, settings, d.id, "  ", usuario_oficina)
    a = decas.anular(conn, settings, d.id, "El cliente cancela el porte", usuario_oficina)
    assert a.estado == "anulado" and a.motivo_cambio == "El cliente cancela el porte"
    assert a.finalizado_en is not None and not a.url_activa and a.url_desactivada_en == a.finalizado_en
    assert a.ruta_pdf and (settings.data_dir / a.ruta_pdf).exists()  # el archivo se conserva
    assert not publicacion.ruta_publica(settings, d.uuid_url).exists()  # la URL se retira en el acto
    assert conn.execute("SELECT COUNT(*) FROM decas WHERE id = ?", (d.id,)).fetchone()[0] == 1
    assert decas.obtener(conn, d.id)[1]  # envíos intactos
    fila = conn.execute("SELECT antes_json, despues_json FROM auditoria WHERE deca_id = ? AND accion = 'anular'",
                        (d.id,)).fetchone()
    assert '"estado": "generado"' in fila["antes_json"] and '"estado": "anulado"' in fila["despues_json"]
    # Un borrador también se puede anular
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    ab = decas.anular(conn, settings, b.id, "Duplicado", usuario_oficina)
    assert ab.estado == "anulado" and ab.finalizado_en is not None and ab.url_desactivada_en is None


def test_buscar(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, usuario_conductor: Usuario,
    deca_generado: Callable[..., Deca], cargador,  # type: ignore[no-untyped-def]
) -> None:
    from datetime import date

    a = deca_generado(fecha_transporte=date(2026, 10, 5))
    b = deca_generado(fecha_transporte=date(2026, 10, 7), matricula_tractora="5555 XYZ",
                      conductor_id=usuario_conductor.id)
    c = deca_generado(usuario=usuario_conductor, fecha_transporte=date(2026, 10, 9))
    decas.marcar_en_ruta(conn, a.id, usuario_oficina)
    ids = lambda xs: [x.id for x in xs]  # noqa: E731
    assert ids(decas.buscar(conn)) == [c.id, b.id, a.id]
    assert ids(decas.buscar(conn, desde=date(2026, 10, 6), hasta="2026-10-08")) == [b.id]
    assert ids(decas.buscar(conn, matricula="5555-xyz")) == [b.id]
    assert ids(decas.buscar(conn, matricula="9876")) == [c.id, b.id, a.id]  # semirremolque R9876BCD
    assert ids(decas.buscar(conn, estado="en_ruta")) == [a.id]
    assert ids(decas.buscar(conn, conductor_id=usuario_conductor.id)) == [c.id, b.id]
    assert ids(decas.buscar(conn, cargador_id=cargador.id, limite=1)) == [c.id]


def test_sin_conductor_no_se_genera(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm]
) -> None:
    """Sin conductor el DeCA no sale en ninguna pantalla ni llega por Telegram a quien conduce."""
    b = decas.crear_borrador(conn, hacer_form(conductor_id=None), usuario_oficina, settings)
    with pytest.raises(decas.ValidacionError) as e:
        decas.generar(conn, settings, b.id, usuario_oficina)
    assert "Asigna el conductor que hará el transporte" in e.value.errores
    assert decas.obtener(conn, b.id)[0].estado == "borrador"

"""Tarea diaria (entrega automática a los 10 días de la creación o del transporte, purga a 13 meses) y copias."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from deca.config import Settings
from deca.db import VERSION_ESQUEMA
from deca.models import Deca, DecaForm, EnvioForm, Usuario
from deca.services import decas, publicacion
from deca.services.tareas import backup_externo, backup_sqlite, restar_meses, tarea_diaria
from deca.tiempo import iso_utc

# Relativa al reloj real y con margen: ``deca_generado`` pone ``creado_en`` = ahora, y la entrega cuenta desde lo
# más tardío entre creación y transporte (una fecha fija dejaría de valer al alcanzarla el reloj)
AHORA = datetime.combine(datetime.now(UTC).date() + timedelta(days=400), time(3, 15), UTC)


@pytest.fixture(autouse=True)
def _sin_cota_de_adelanto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Estos DeCA se crean con el reloj real y fechas de transporte alrededor de AHORA (400 días vista)."""
    monkeypatch.setattr(decas, "MAX_DIAS_ADELANTO", 1000)


def _fijar(conn: sqlite3.Connection, deca_id: int, **campos: object) -> None:
    for k, v in campos.items():
        conn.execute(f"UPDATE decas SET {k} = ? WHERE id = ?", (iso_utc(v) if isinstance(v, datetime) else v, deca_id))


def _entregado_hace(conn: sqlite3.Connection, deca_generado: Callable[..., Deca], delta: timedelta,
                    **kw: object) -> Deca:
    d = deca_generado(**kw)
    _fijar(conn, d.id, estado="entregado", url_activa=0, finalizado_en=AHORA - delta, modificado_en=AHORA - delta)
    return decas.obtener(conn, d.id)[0]


def _url_activa(conn: sqlite3.Connection, deca_id: int) -> bool:
    return bool(conn.execute("SELECT url_activa FROM decas WHERE id = ?", (deca_id,)).fetchone()[0])


TODO_A_CERO = {
    "entregados": 0, "purgados": 0, "terceros_purgados": 0, "rechazadas_purgadas": 0, "originales_purgados": 0,
}


def test_entrega_automatica_a_los_10_dias(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, deca_generado: Callable[..., Deca],
    hacer_form: Callable[..., DecaForm],
) -> None:
    hoy = AHORA.date()  # 03:15 UTC = 04:15 en Madrid, mismo día
    nueve = deca_generado(fecha_transporte=hoy - timedelta(days=9))
    diez = deca_generado(fecha_transporte=hoy - timedelta(days=10))
    en_ruta = deca_generado(fecha_transporte=hoy - timedelta(days=20))
    decas.marcar_en_ruta(conn, en_ruta.id, usuario_oficina)
    borrador = decas.crear_borrador(conn, hacer_form(fecha_transporte=hoy - timedelta(days=30)), usuario_oficina,
                                    settings)

    r = tarea_diaria(conn, settings, AHORA)

    assert r["entregados"] == 2
    assert _url_activa(conn, nueve.id) and publicacion.ruta_publica(settings, nueve.uuid_url).exists()
    assert decas.obtener(conn, nueve.id)[0].estado == "generado"
    for d in (diez, en_ruta):
        e = decas.obtener(conn, d.id)[0]
        assert e.estado == "entregado" and e.finalizado_en == AHORA and not e.url_activa
        assert not publicacion.ruta_publica(settings, d.uuid_url).exists()
        assert (settings.data_dir / str(d.ruta_pdf)).exists()  # el archivo se conserva 13 meses
        fila = conn.execute("SELECT url_desactivada_en FROM decas WHERE id = ?", (d.id,)).fetchone()
        assert fila[0] == iso_utc(AHORA)
    aud = conn.execute("SELECT usuario, usuario_id FROM auditoria WHERE deca_id = ? AND accion = 'entrega_automatica'",
                       (diez.id,)).fetchone()
    assert aud["usuario"] == "sistema" and aud["usuario_id"] is None
    assert decas.obtener(conn, borrador.id)[0].estado == "borrador"
    assert tarea_diaria(conn, settings, AHORA) == TODO_A_CERO  # idempotente


def test_entrega_automatica_cuenta_dias_en_hora_de_madrid(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    # 23:30 UTC de la víspera de AHORA ya es el día de AHORA en Madrid: el transporte de hace 10 días cumple
    noche = datetime.combine(AHORA.date() - timedelta(days=1), time(23, 30), UTC)
    d = deca_generado(fecha_transporte=AHORA.date() - timedelta(days=10))
    assert tarea_diaria(conn, settings, noche)["entregados"] == 1
    assert decas.obtener(conn, d.id)[0].estado == "entregado"


def test_anulado_se_purga_por_finalizado_en(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado()
    a = decas.anular(conn, settings, d.id, "Cancelado", usuario_oficina)
    assert not a.url_activa and not publicacion.ruta_publica(settings, d.uuid_url).exists()
    # modificado_en antiguo no basta: la purga mira finalizado_en.
    _fijar(conn, d.id, modificado_en=restar_meses(AHORA, 20), finalizado_en=AHORA - timedelta(days=8))
    assert tarea_diaria(conn, settings, AHORA) == TODO_A_CERO
    assert (settings.data_dir / str(a.ruta_pdf)).exists()
    _fijar(conn, d.id, finalizado_en=restar_meses(AHORA, 14))
    assert tarea_diaria(conn, settings, AHORA)["purgados"] == 1
    assert not (settings.data_dir / str(a.ruta_pdf)).exists()
    assert conn.execute("SELECT hash_pdf FROM decas WHERE id = ?", (d.id,)).fetchone()[0] == a.hash_pdf


def _foto(conn: sqlite3.Connection, settings: Settings, usuario: Usuario, nombre: str) -> tuple[int, object]:
    ruta = settings.fotos_dir / "2026" / "10" / nombre
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(b"jpeg" + nombre.encode())
    foto_id = conn.execute(
        "INSERT INTO fotos (ruta, sha256, subido_por, subido_en) VALUES (?, ?, ?, '2026-10-01T06:00:00Z')",
        (f"fotos/2026/10/{nombre}", hashlib.sha256(nombre.encode()).hexdigest(), usuario.id),
    ).lastrowid
    return foto_id, ruta


def test_purga_a_13_meses_solo_finalizados(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    foto_viejo, ruta_foto_viejo = _foto(conn, settings, usuario_oficina, "vieja.jpg")
    envio = lambda f: [EnvioForm(origen="A", destino="B", naturaleza="C", peso_kg=1, foto_id=f)]  # noqa: E731
    hace_13m = restar_meses(AHORA, 13) - timedelta(hours=1)
    viejo = _entregado_hace(conn, deca_generado, AHORA - hace_13m, envios=envio(foto_viejo))

    casi = _entregado_hace(conn, deca_generado, AHORA - restar_meses(AHORA, 13) - timedelta(days=1))
    # Generado hace mucho pero sin finalizar: nunca se purga.
    sin_finalizar = deca_generado()
    _fijar(conn, sin_finalizar.id, generado_en=hace_13m, modificado_en=hace_13m, creado_en=hace_13m)

    r = tarea_diaria(conn, settings, AHORA)

    assert r["purgados"] == 1
    fila = conn.execute("SELECT * FROM decas WHERE id = ?", (viejo.id,)).fetchone()
    assert fila is not None and fila["ruta_pdf"] is None and fila["hash_pdf"] == viejo.hash_pdf
    assert not (settings.data_dir / str(viejo.ruta_pdf)).exists()
    assert not ruta_foto_viejo.exists()  # type: ignore[attr-defined]
    assert conn.execute("SELECT COUNT(*) FROM envios WHERE deca_id = ?", (viejo.id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM fotos WHERE id = ?", (foto_viejo,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE deca_id = ? AND accion = 'generar'",
                        (viejo.id,)).fetchone()[0] == 1  # la auditoría se conserva
    for d in (casi, sin_finalizar):
        assert (settings.data_dir / str(d.ruta_pdf)).exists()
        assert decas.obtener(conn, d.id)[1]
    assert tarea_diaria(conn, settings, AHORA)["purgados"] == 0


def test_purga_con_fichero_que_no_se_puede_borrar_se_reintenta(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si el PDF no se puede borrar (permisos, disco), la fila sigue apuntándolo y la purga lo reintenta:
    nunca queda un PDF con datos personales en disco que ninguna fila referencia."""
    viejo = _entregado_hace(conn, deca_generado, AHORA - restar_meses(AHORA, 13) + timedelta(days=1))
    pdf = settings.data_dir / str(viejo.ruta_pdf)
    unlink = Path.unlink

    def falla(self: Path, missing_ok: bool = False) -> None:
        if self == pdf:
            raise PermissionError("sin permiso")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", falla)
    with pytest.raises(PermissionError):
        tarea_diaria(conn, settings, AHORA)
    assert pdf.exists()
    assert conn.execute("SELECT ruta_pdf FROM decas WHERE id = ?", (viejo.id,)).fetchone()[0] == viejo.ruta_pdf

    monkeypatch.setattr(Path, "unlink", unlink)
    assert tarea_diaria(conn, settings, AHORA)["purgados"] == 1
    assert not pdf.exists()


def test_purga_conserva_foto_compartida_con_version_viva(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    foto_id, ruta = _foto(conn, settings, usuario_oficina, "compartida.jpg")
    envios = [EnvioForm(origen="A", destino="B", naturaleza="C", peso_kg=1, foto_id=foto_id)]
    v1 = deca_generado(envios=envios)
    v2 = decas.modificar(conn, settings, v1.id, hacer_form(envios=envios), "corrección", usuario_oficina)
    hace = restar_meses(AHORA, 14)
    _fijar(conn, v1.id, modificado_en=hace)

    assert tarea_diaria(conn, settings, AHORA)["purgados"] == 1
    assert ruta.exists()  # type: ignore[attr-defined]
    assert decas.obtener(conn, v2.id)[1][0].foto_id == foto_id


def test_restar_meses() -> None:
    assert restar_meses(datetime(2027, 3, 31, tzinfo=UTC), 1) == datetime(2027, 2, 28, tzinfo=UTC)
    assert restar_meses(datetime(2027, 12, 15, tzinfo=UTC), 13) == datetime(2026, 11, 15, tzinfo=UTC)
    assert restar_meses(datetime(2028, 3, 31, tzinfo=UTC), 1) == datetime(2028, 2, 29, tzinfo=UTC)


def test_backup_crea_fichero_legible_y_rota(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca], tmp_path
) -> None:  # type: ignore[no-untyped-def]
    d = deca_generado()
    destino = tmp_path / "backups"
    destino.mkdir()
    viejo = destino / "deca-20200101-000000.sqlite"
    viejo.write_bytes(b"")
    ajeno = destino / "otra-cosa.sqlite"
    ajeno.write_bytes(b"")

    ruta = backup_sqlite(settings, destino)

    assert ruta.parent == destino and ruta.name.startswith("deca-") and ruta.suffix == ".sqlite"
    copia = sqlite3.connect(ruta)
    try:
        assert copia.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copia.execute("SELECT numero FROM decas WHERE id = ?", (d.id,)).fetchone()[0] == d.numero
        assert copia.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    finally:
        copia.close()
    assert not viejo.exists() and ajeno.exists()
    assert ruta.stat().st_mode & 0o077 == 0  # la copia lleva la BD entera: solo el dueño la lee


def test_entrega_automatica_cuenta_desde_la_creacion_si_es_posterior_al_transporte(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    """Un DeCA creado días después de su transporte sigue accesible 10 días desde que se creó."""
    d = deca_generado(fecha_transporte=AHORA.date() - timedelta(days=30))
    _fijar(conn, d.id, creado_en=AHORA - timedelta(days=9))
    assert tarea_diaria(conn, settings, AHORA)["entregados"] == 0 and _url_activa(conn, d.id)
    assert tarea_diaria(conn, settings, AHORA + timedelta(days=1))["entregados"] == 1
    assert decas.obtener(conn, d.id)[0].estado == "entregado"


def test_plazo_de_entrega_por_defecto_es_10_dias() -> None:
    assert Settings.model_fields["dias_entrega_automatica"].default == 10


@pytest.mark.parametrize("dias", range(32))
def test_barrido_entrega_automatica(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca], dias: int,
) -> None:
    d = deca_generado(fecha_transporte=AHORA.date() - timedelta(days=dias))
    tarea_diaria(conn, settings, AHORA)
    assert _url_activa(conn, d.id) == (dias < settings.dias_entrega_automatica)


def test_purga_no_borra_el_fichero_de_una_foto_repetida_en_otro_borrador(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, cargador,  # type: ignore[no-untyped-def]
) -> None:
    """La misma imagen subida dos veces da dos filas de ``fotos`` con el mismo fichero."""
    import io

    from PIL import Image

    from deca.services import captura

    buf = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(buf, "PNG")
    r1 = captura.crear_borrador_desde_fotos(conn, settings, usuario_oficina, [buf.getvalue()])
    r2 = captura.crear_borrador_desde_fotos(conn, settings, usuario_oficina, [buf.getvalue()])
    rutas = {r[0] for r in conn.execute("SELECT ruta FROM fotos")}
    assert len(rutas) == 1  # mismo fichero
    decas.anular(conn, settings, r1.borrador.id, "prueba", usuario_oficina)
    # Relativa al reloj real (la anulación usa ``ahora``); 430 días > 13 meses en cualquier calendario
    assert tarea_diaria(conn, settings, datetime.now(UTC) + timedelta(days=430))["purgados"] == 1
    ruta = conn.execute("SELECT ruta FROM fotos WHERE deca_id = ?", (r2.borrador.id,)).fetchone()[0]
    assert (settings.data_dir / ruta).is_file()


@pytest.mark.skipif(shutil.which("openssl") is None, reason="sin openssl")
def test_backup_externo_cifrado_ida_y_vuelta(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca], tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    """Solo con la clave privada se recupera la BD y el archivo de PDF; el tar no viaja en claro."""
    d = deca_generado()
    clave, cert = tmp_path / "clave.pem", tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=deca",
                    "-keyout", str(clave), "-out", str(cert)], check=True, capture_output=True)
    destino = tmp_path / "externo"
    fichero = backup_externo(settings, destino, cert)
    assert re.fullmatch(r"deca-completo-\d{8}-\d{6}\.tar\.gz\.p7m", fichero.name)
    assert [f.name for f in destino.iterdir()] == [fichero.name]  # sin temporales
    with pytest.raises(tarfile.ReadError), tarfile.open(fichero):  # cifrado, no un tar en claro
        pass
    plano = tmp_path / "plano.tar.gz"
    subprocess.run(["openssl", "cms", "-decrypt", "-binary", "-inform", "DER", "-inkey", str(clave),
                    "-in", str(fichero), "-out", str(plano)], check=True, capture_output=True)
    restaurado = tmp_path / "restaurado"
    with tarfile.open(plano) as tar:
        tar.extractall(restaurado, filter="data")
    assert (restaurado / (d.ruta_pdf or "")).read_bytes() == (settings.data_dir / (d.ruta_pdf or "")).read_bytes()
    bd = sqlite3.connect(restaurado / "deca.sqlite")
    assert bd.execute("SELECT numero FROM decas WHERE id = ?", (d.id,)).fetchone()[0] == d.numero
    bd.close()


def test_tarea_diaria_purga_las_fotos_rechazadas_a_los_14_dias(settings: Settings, conn: sqlite3.Connection) -> None:
    settings.rechazadas_dir.mkdir(parents=True)
    vieja, reciente = settings.rechazadas_dir / "a.jpg", settings.rechazadas_dir / "b.jpg"
    for f in (vieja, reciente):
        f.write_bytes(b"x")
    ahora = datetime(2026, 10, 30, tzinfo=UTC)
    os.utime(vieja, (ahora.timestamp() - 15 * 86400,) * 2)
    os.utime(reciente, (ahora.timestamp() - 13 * 86400,) * 2)
    assert tarea_diaria(conn, settings, ahora)["rechazadas_purgadas"] == 1
    assert not vieja.exists() and reciente.exists()


def test_tarea_diaria_purga_los_originales_de_medicion_a_los_14_dias(
    settings: Settings, conn: sqlite3.Connection,
) -> None:
    settings.originales_dir.mkdir(parents=True)
    vieja, reciente = settings.originales_dir / "a.img", settings.originales_dir / "b.img"
    for f in (vieja, reciente):
        f.write_bytes(b"x")
    ahora = datetime(2026, 11, 30, tzinfo=UTC)
    os.utime(vieja, (ahora.timestamp() - 15 * 86400,) * 2)
    os.utime(reciente, (ahora.timestamp() - 13 * 86400,) * 2)
    assert tarea_diaria(conn, settings, ahora)["originales_purgados"] == 1
    assert not vieja.exists() and reciente.exists()


def test_backup_fallido_no_deja_una_copia_vacia(settings: Settings, tmp_path: Path) -> None:
    """Con la BD dañada la copia falla: no debe quedar un fichero de 0 bytes con nombre de copia válida (el bucle
    de Docker lo reintenta cada minuto y alguien podría restaurarlo)."""
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    settings.db_path.write_bytes(b"esto no es una base de datos SQLite" * 100)
    destino = tmp_path / "copias"
    with pytest.raises(sqlite3.DatabaseError):
        backup_sqlite(settings, destino)
    assert list(destino.iterdir()) == []


def test_los_borradores_no_se_purgan_solos(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm],
) -> None:
    """LEGAL.md: un borrador no es un DeCA emitido; la purga por retención no lo toca, por viejo que sea."""
    from deca.services import decas

    borrador = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    hace_2_anos = AHORA - timedelta(days=730)
    # finalizado_en también viejo: que lo salve el estado, no que la fecha de fin esté vacía
    _fijar(conn, borrador.id, creado_en=hace_2_anos, modificado_en=hace_2_anos, finalizado_en=hace_2_anos)
    tarea_diaria(conn, settings, AHORA)
    fila = conn.execute("SELECT estado FROM decas WHERE id = ?", (borrador.id,)).fetchone()
    assert fila is not None and fila["estado"] == "borrador"
    assert conn.execute("SELECT COUNT(*) FROM envios WHERE deca_id = ?", (borrador.id,)).fetchone()[0] == 1

"""Tareas programadas (cron diario en UTC): entrega automática (retira la URL), purgar a ``MESES_RETENCION``
meses (también las copias de DeCA de terceros) y copia de SQLite."""

from __future__ import annotations

import calendar
import logging
import os
import re
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from deca.config import Settings
from deca.db import transaccion
from deca.services import auditoria, decas, publicacion
from deca.tiempo import a_utc, ahora_utc, iso_utc

log = logging.getLogger(__name__)

DIAS_CONSERVAR_BACKUPS = 30
DIAS_CONSERVAR_RECHAZADAS = 14
DIAS_CONSERVAR_ORIGINALES = 14
_NOMBRE_BACKUP = re.compile(r"^deca-(\d{8}-\d{6})\.sqlite$")
_NOMBRE_EXTERNO = re.compile(r"^deca-completo-(\d{8}-\d{6})\.tar\.gz\.p7m$")
# Fecha de fin de servicio: entregado/anulado → finalizado_en; sustituido → modificado_en.
# (todos retiran su URL en el acto: anular, modificar o la entrega automática; aquí solo cuenta la purga.)
_FIN_SERVICIO = "CASE WHEN estado = 'sustituido' THEN modificado_en ELSE finalizado_en END"


def restar_meses(dt: datetime, meses: int) -> datetime:
    """``dt`` menos ``meses`` meses naturales (31-mar − 1 mes = 28/29-feb)."""
    total = dt.year * 12 + dt.month - 1 - meses
    anio, mes = divmod(total, 12)
    mes += 1
    dia = min(dt.day, calendar.monthrange(anio, mes)[1])
    return dt.replace(year=anio, month=mes, day=dia)


def _purgar(conn: sqlite3.Connection, settings: Settings, ahora: datetime) -> int:
    """Borra PDF de archivo, fotos y envíos de DeCA finalizados hace más de ``meses_retencion``.

    La fila ``decas`` (con ``hash_pdf``) y la auditoría se conservan siempre.
    """
    limite = iso_utc(restar_meses(ahora, settings.meses_retencion))
    marcas = ",".join("?" * len(decas.ESTADOS_FINALIZADOS))
    filas = conn.execute(
        f"SELECT id, ruta_pdf, uuid_url FROM decas d WHERE estado IN ({marcas})"
        f" AND {_FIN_SERVICIO} < ?"
        f" AND (ruta_pdf IS NOT NULL OR EXISTS (SELECT 1 FROM envios e WHERE e.deca_id = d.id)"
        f"      OR EXISTS (SELECT 1 FROM fotos f WHERE f.deca_id = d.id))",
        (*decas.ESTADOS_FINALIZADOS, limite),
    ).fetchall()
    for fila in filas:
        deca_id = fila["id"]
        a_borrar: list[Path] = []
        with transaccion(conn):
            candidatas = {
                r[0] for r in conn.execute(
                    "SELECT id FROM fotos WHERE deca_id = ?"
                    " UNION SELECT foto_id FROM envios WHERE deca_id = ? AND foto_id IS NOT NULL",
                    (deca_id, deca_id),
                )
            }
            envios_borrados = conn.execute("DELETE FROM envios WHERE deca_id = ?", (deca_id,)).rowcount
            fotos_borradas = 0
            for foto_id in sorted(candidatas):
                # Una foto compartida con una versión posterior aún viva se conserva.
                if conn.execute("SELECT 1 FROM envios WHERE foto_id = ?", (foto_id,)).fetchone():
                    continue
                ruta = conn.execute("SELECT ruta FROM fotos WHERE id = ?", (foto_id,)).fetchone()
                if ruta is None:
                    continue
                conn.execute("DELETE FROM fotos WHERE id = ?", (foto_id,))
                # La misma imagen subida dos veces comparte fichero: se borra con la última fila.
                if conn.execute("SELECT 1 FROM fotos WHERE ruta = ?", (ruta[0],)).fetchone() is None:
                    a_borrar.append(settings.data_dir / ruta[0])
                fotos_borradas += 1
            if fila["ruta_pdf"]:
                a_borrar.append(settings.data_dir / fila["ruta_pdf"])
            conn.execute("UPDATE decas SET ruta_pdf = NULL WHERE id = ?", (deca_id,))
            auditoria.registrar(
                conn, deca_id=deca_id, accion="purgar", usuario=None,
                antes={"ruta_pdf": fila["ruta_pdf"], "envios": envios_borrados, "fotos": fotos_borradas},
                despues={"ruta_pdf": None},
            )
            # Dentro de la transacción: si un fichero no se puede borrar, la fila sigue apuntándolo y se reintenta.
            publicacion.desactivar(settings, fila["uuid_url"])
            for ruta in a_borrar:
                ruta.unlink(missing_ok=True)
    return len(filas)


def _purgar_terceros(conn: sqlite3.Connection, settings: Settings, ahora: datetime) -> int:
    """Borra el PDF de las copias de DeCA de terceros guardadas hace más de ``meses_retencion``;
    la fila y la auditoría se conservan."""
    limite = iso_utc(restar_meses(ahora, settings.meses_retencion))
    filas = conn.execute(
        "SELECT id, ruta_pdf FROM decas_terceros WHERE ruta_pdf IS NOT NULL AND guardado_en < ?", (limite,)
    ).fetchall()
    for fila in filas:
        with transaccion(conn):
            conn.execute("UPDATE decas_terceros SET ruta_pdf = NULL, purgado_en = ? WHERE id = ?",
                         (iso_utc(ahora), fila["id"]))
            auditoria.registrar(conn, deca_id=None, accion="purgar_tercero", usuario=None,
                                antes={"tercero_id": fila["id"], "ruta_pdf": fila["ruta_pdf"]},
                                despues={"tercero_id": fila["id"], "ruta_pdf": None})
            # Dos importaciones del mismo PDF (URL distintas) comparten fichero: se borra con la última. Dentro de
            # la transacción, como en ``_purgar``.
            if conn.execute("SELECT 1 FROM decas_terceros WHERE ruta_pdf = ?", (fila["ruta_pdf"],)).fetchone() is None:
                (settings.data_dir / fila["ruta_pdf"]).unlink(missing_ok=True)
    return len(filas)


def _purgar_viejos(carpeta: Path, patron: str, dias: int, ahora: datetime) -> int:
    """Borra de ``carpeta`` los ficheros ``patron`` modificados hace más de ``dias`` días."""
    limite = (ahora - timedelta(days=dias)).timestamp()
    viejos = [f for f in carpeta.glob(patron) if f.stat().st_mtime < limite]
    for f in viejos:
        f.unlink(missing_ok=True)
    return len(viejos)


# Latidos en la auditoría (append-only): `vigilar` avisa si faltan (``vigilancia.HORAS_SIN_TAREA``)
ACCION_TAREA_DIARIA = "tarea_diaria"
ACCION_COPIA = "copia_bd"
ACCION_COPIA_COMPLETA = "copia_completa"


def registrar_copia(conn: sqlite3.Connection, fichero: Path, accion: str = ACCION_COPIA) -> None:
    auditoria.registrar(conn, deca_id=None, accion=accion, usuario=None, antes=None,
                        despues={"fichero": fichero.name})


def tarea_diaria(conn: sqlite3.Connection, settings: Settings, ahora: datetime | None = None) -> dict[str, Any]:
    """Da por entregados los DeCA vencidos (retira su URL) y purga lo que supera la retención. Idempotente."""
    ahora = a_utc(ahora) if ahora else ahora_utc()
    resultado = {
        "entregados": decas.entregar_vencidos(conn, settings, ahora),
        "purgados": _purgar(conn, settings, ahora),
        "terceros_purgados": _purgar_terceros(conn, settings, ahora),
        # Fotos rechazadas por QR ilegible y originales de medición
        "rechazadas_purgadas": _purgar_viejos(settings.rechazadas_dir, "*.jpg", DIAS_CONSERVAR_RECHAZADAS, ahora),
        "originales_purgados": _purgar_viejos(settings.originales_dir, "*.img", DIAS_CONSERVAR_ORIGINALES, ahora),
    }
    auditoria.registrar(conn, deca_id=None, accion=ACCION_TAREA_DIARIA, usuario=None, antes=None, despues=resultado)
    log.info("Tarea diaria: %s", resultado)
    return resultado


def backup_sqlite(settings: Settings, destino: Path) -> Path:
    """Copia consistente con la API de backup de SQLite a ``destino/deca-AAAAMMDD-HHMMSS.sqlite``.

    Borra del mismo destino las copias con más de 30 días (según la fecha del nombre).
    """
    destino = Path(destino)
    destino.mkdir(parents=True, exist_ok=True)
    ahora = ahora_utc()
    fichero = destino / f"deca-{ahora:%Y%m%d-%H%M%S}.sqlite"
    # La copia lleva la BD entera: se crea 0600 antes de escribir nada en ella, sea cual sea el umask de quien
    # la lance (la CLI fija 027, pero una copia puede llamarse desde otro proceso)
    os.close(os.open(fichero, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        with closing(sqlite3.connect(settings.db_path)) as origen, closing(sqlite3.connect(fichero)) as copia:
            origen.backup(copia)
    except BaseException:
        fichero.unlink(missing_ok=True)  # una copia fallida no deja un fichero con nombre de copia válida
        raise
    _rotar(destino, _NOMBRE_BACKUP, ahora)
    log.info("Copia de SQLite en %s", fichero)
    return fichero


def _rotar(destino: Path, patron: re.Pattern[str], ahora: datetime) -> None:
    """Borra de ``destino`` las copias con más de ``DIAS_CONSERVAR_BACKUPS`` días (fecha del nombre)."""
    limite = ahora - timedelta(days=DIAS_CONSERVAR_BACKUPS)
    for f in destino.iterdir():
        m = patron.match(f.name)
        if m and a_utc(datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")) < limite:
            f.unlink(missing_ok=True)
            log.info("Copia antigua borrada: %s", f.name)


def backup_externo(settings: Settings, destino: Path, certificado: Path) -> Path:
    """Copia completa cifrada para sacarla del VPS: BD (copia consistente) + ``pdf/``, ``fotos/`` y
    ``terceros/`` en un tar.gz cifrado con ``openssl cms`` para el certificado X.509 ``certificado``.

    En el VPS solo vive el certificado público: quien lo comprometa no puede leer las copias. Se descifra
    con la clave privada (``openssl cms -decrypt -binary -inform DER -inkey clave.pem``). ``data/public``
    no se copia: son duplicados del archivo. Rota como ``backup_sqlite``.
    """
    destino = Path(destino)
    destino.mkdir(parents=True, exist_ok=True)
    ahora = ahora_utc()
    fichero = destino / f"deca-completo-{ahora:%Y%m%d-%H%M%S}.tar.gz.p7m"
    with tempfile.TemporaryDirectory(dir=destino, prefix=".tmp-") as tmp:
        bd = backup_sqlite(settings, Path(tmp) / "bd")
        paquete = Path(tmp) / "deca.tar.gz"
        with tarfile.open(paquete, "w:gz") as tar:
            tar.add(bd, arcname="deca.sqlite")
            for carpeta in (settings.pdf_dir, settings.fotos_dir, settings.terceros_dir):
                if carpeta.is_dir():
                    tar.add(carpeta, arcname=carpeta.name)
        cifrado = Path(tmp) / "deca.p7m"
        subprocess.run(
            ["openssl", "cms", "-encrypt", "-binary", "-aes256", "-outform", "DER",
             "-in", str(paquete), "-out", str(cifrado), str(certificado)],
            check=True, capture_output=True,
        )
        cifrado.chmod(0o640)
        cifrado.replace(fichero)
    _rotar(destino, _NOMBRE_EXTERNO, ahora)
    log.info("Copia completa cifrada en %s (%d bytes)", fichero, fichero.stat().st_size)
    return fichero

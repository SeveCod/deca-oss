"""Ciclo de vida del DeCA.

``borrador → generado → en_ruta → entregado``. Desde ``generado`` o ``en_ruta`` toda corrección es
una versión nueva (``modificar``) y la anterior queda ``sustituido``. ``anular`` nunca borra filas.
«Entregado» no se marca a mano: lo pone ``entregar_vencidos`` desde la tarea diaria.

Errores que ve la capa web: ``NoEncontrado``, ``TransicionInvalida`` y ``ValidacionError``
(con la lista ``errores`` para mostrar en el formulario). Todos heredan de ``DecaError``.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import math
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from deca.config import PLACEHOLDER, Settings
from deca.db import transaccion
from deca.models import (
    PREFIJO_BORRADOR,
    TAMANO_MAX_PDF,
    Cargador,
    Deca,
    DecaForm,
    Envio,
    EstadoDeca,
    Usuario,
    normalizar_matricula,
)
from deca.services import auditoria, coherencia, notificaciones, publicacion
from deca.services.numeracion import siguiente_numero
from deca.services.pdf import render_pdf
from deca.services.qr import qr_png
from deca.tiempo import a_madrid, ahora_utc, iso_utc

log = logging.getLogger(__name__)


# Desde estos estados un DeCA se corrige con ``modificar()`` (versión nueva). Lo usan el servicio, las rutas y la
# plantilla del detalle: una sola lista para que el botón y la regla no diverjan.
ESTADOS_MODIFICABLES: tuple[EstadoDeca, ...] = ("generado", "en_ruta")
# Oficina puede anular un borrador o un DeCA aún vivo (el servicio y el botón del detalle)
ESTADOS_ANULABLES: tuple[EstadoDeca, ...] = ("borrador", *ESTADOS_MODIFICABLES)
# No son documentos que enseñar en una lista del día: el borrador no se ha emitido y el sustituido tiene sucesor
ESTADOS_SIN_DOCUMENTO: tuple[EstadoDeca, ...] = ("borrador", "sustituido")
# Emitidos y ya cerrados: su URL pública no está activa y, pasado el plazo de conservación, se purgan
ESTADOS_FINALIZADOS: tuple[EstadoDeca, ...] = ("sustituido", "anulado", "entregado")


class DecaError(Exception):
    """Error de dominio del DeCA."""


class NoEncontrado(DecaError):
    pass


class TransicionInvalida(DecaError):
    pass


class ValidacionError(DecaError):
    def __init__(self, errores: list[str]) -> None:
        super().__init__("; ".join(errores))
        self.errores = errores


# ---------------------------------------------------------------- lectura


def _deca(conn: sqlite3.Connection, deca_id: int) -> Deca:
    row = conn.execute("SELECT * FROM decas WHERE id = ?", (deca_id,)).fetchone()
    if row is None:
        raise NoEncontrado(f"DeCA {deca_id} no existe")
    return Deca.from_row(row)


def _envios(conn: sqlite3.Connection, deca_id: int) -> list[Envio]:
    rows = conn.execute("SELECT * FROM envios WHERE deca_id = ? ORDER BY orden, id", (deca_id,))
    return [Envio.from_row(r) for r in rows]


def obtener(conn: sqlite3.Connection, deca_id: int) -> tuple[Deca, list[Envio], Cargador]:
    """DeCA, envíos y cargador. Emitido el DeCA, el cargador sale con los datos congelados al emitir (los del
    PDF), no con los de su ficha actual. Los emitidos antes del esquema v12 no tienen copia: usan la ficha."""
    deca = _deca(conn, deca_id)
    row = conn.execute("SELECT * FROM cargadores WHERE id = ?", (deca.cargador_id,)).fetchone()
    cargador = Cargador.from_row(row)
    if deca.cargador_razon_social is not None:
        cargador = cargador.model_copy(update={
            "razon_social": deca.cargador_razon_social,
            "nif": deca.cargador_nif,
            "domicilio": deca.cargador_domicilio,
        })
    return deca, _envios(conn, deca_id), cargador


def _congelar_cargador(conn: sqlite3.Connection, deca_id: int, cargador: Cargador) -> None:
    """Copia en la fila los datos del cargador que van a ir al PDF (art. 6 a): editar después la ficha no
    cambia lo que la app muestra de un DeCA ya emitido."""
    _set(
        conn, deca_id, cargador_razon_social=cargador.razon_social, cargador_nif=cargador.nif,
        cargador_domicilio=cargador.domicilio,
    )


# DeCA que el cargador ve en su ejemplar (art. 8): emitidos (sin borradores) y con el PDF aún archivado
_EJEMPLAR_CARGADOR = "cargador_id = ? AND estado != 'borrador' AND ruta_pdf IS NOT NULL"


def de_cargador(conn: sqlite3.Connection, cargador_id: int) -> list[tuple[Deca, Envio | None]]:
    """DeCA emitidos para ese cargador que aún conservan el PDF archivado (todas las versiones, sin
    borradores), del más reciente al más antiguo, con su primer envío. Es el ejemplar del art. 8."""
    filas = conn.execute(
        f"SELECT * FROM decas WHERE {_EJEMPLAR_CARGADOR} ORDER BY generado_en DESC, version DESC", (cargador_id,),
    ).fetchall()
    # Primer envío de cada DeCA en una sola consulta (no una por DeCA)
    primeros: dict[int, Envio] = {}
    for r in conn.execute(
        f"SELECT * FROM envios WHERE deca_id IN (SELECT id FROM decas WHERE {_EJEMPLAR_CARGADOR})"
        " ORDER BY deca_id, orden, id", (cargador_id,),
    ):
        primeros.setdefault(r["deca_id"], Envio.from_row(r))
    return [(Deca.from_row(f), primeros.get(f["id"])) for f in filas]


def pdf_de_cargador(
    conn: sqlite3.Connection, settings: Settings, cargador_id: int, deca_id: int,
) -> tuple[Deca, Path] | None:
    """DeCA y PDF archivado de su ejemplar, si ese DeCA está en la lista de ``de_cargador``; None si no."""
    fila = conn.execute(f"SELECT * FROM decas WHERE id = ? AND {_EJEMPLAR_CARGADOR}", (deca_id, cargador_id)).fetchone()
    if fila is None:
        return None
    deca = Deca.from_row(fila)
    try:
        return deca, pdf_archivado(settings, deca)
    except NoEncontrado:
        return None


def pdf_archivado(settings: Settings, deca: Deca) -> Path:
    """PDF archivado (``MESES_RETENCION`` meses) de un DeCA emitido, comprobado contra el ``hash_pdf`` guardado al
    generarlo."""
    ruta = settings.data_dir / deca.ruta_pdf if deca.ruta_pdf else None
    if ruta is None or not ruta.is_file():
        raise NoEncontrado(f"PDF archivado del DeCA {deca.id}")
    if hashlib.sha256(ruta.read_bytes()).hexdigest() != deca.hash_pdf:
        log.error("El PDF archivado del DeCA %s no coincide con su hash", deca.id)
        raise DecaError("El PDF archivado no coincide con el emitido; avisa a quien mantiene la aplicación.")
    return ruta


def republicar_activos(conn: sqlite3.Connection, settings: Settings) -> tuple[int, list[int]]:
    """Tras restaurar una copia completa (``data/public`` no va en ella): vuelve a publicar el PDF de cada DeCA con
    la URL activa desde su archivo, comprobado contra su ``hash_pdf``. Devuelve (publicados, ids sin PDF válido)."""
    publicados, fallos = 0, []
    for fila in conn.execute("SELECT * FROM decas WHERE url_activa = 1 ORDER BY id").fetchall():
        deca = Deca.from_row(fila)
        try:
            ruta = pdf_archivado(settings, deca)
        except DecaError:  # sin archivo o con otro contenido: no se publica nada que no sea lo emitido
            fallos.append(deca.id)
            continue
        publicacion.publicar(settings, deca.uuid_url, ruta.read_bytes())
        publicados += 1
    return publicados, fallos


def verificacion(conn: sqlite3.Connection, uuid_url: str) -> tuple[Deca, Deca] | None:
    """El DeCA emitido de esa URL y la última versión emitida de su número, que puede ser él mismo (None si no
    existe o es un borrador). La última hace falta para no presentar como vigente un número que se anuló después.

    Es lo único que enseña la página pública de verificación: sin datos de la carga ni de las personas.
    """
    fila = conn.execute(
        "SELECT * FROM decas WHERE uuid_url = ? AND estado != 'borrador' AND hash_pdf IS NOT NULL", (uuid_url,)
    ).fetchone()
    if fila is None:
        return None
    deca = Deca.from_row(fila)
    ultima = conn.execute(
        "SELECT * FROM decas WHERE numero = ? AND estado != 'borrador' ORDER BY version DESC LIMIT 1", (deca.numero,)
    ).fetchone()
    return deca, Deca.from_row(ultima)


_FOTOS_DEL_DECA = "(deca_id = ? OR id IN (SELECT foto_id FROM envios WHERE deca_id = ?))"


def fotos_de(conn: sqlite3.Connection, deca_id: int) -> list[int]:
    """Ids de las fotos del DeCA: ligadas a él o usadas por alguno de sus envíos."""
    return [f[0] for f in conn.execute(f"SELECT id FROM fotos WHERE {_FOTOS_DEL_DECA} ORDER BY id",
                                       (deca_id, deca_id))]


def ruta_foto(conn: sqlite3.Connection, deca_id: int, foto_id: int) -> str:
    """Ruta guardada de una foto del DeCA; ``NoEncontrado`` si no es suya (único sitio que lo decide)."""
    fila = conn.execute(f"SELECT ruta FROM fotos WHERE id = ? AND {_FOTOS_DEL_DECA}",
                        (foto_id, deca_id, deca_id)).fetchone()
    if fila is None:
        raise NoEncontrado(f"foto {foto_id}")
    return str(fila["ruta"])


def versiones(conn: sqlite3.Connection, numero: str) -> list[Deca]:
    """Todas las versiones de un número, de la más antigua a la más reciente."""
    rows = conn.execute("SELECT * FROM decas WHERE numero = ? ORDER BY version", (numero,))
    return [Deca.from_row(r) for r in rows]


def ultima_emitida(versiones_de_un_numero: list[Deca]) -> Deca | None:
    """La versión más reciente que no es borrador (``versiones`` las da de la más antigua a la más reciente)."""
    emitidas = [d for d in versiones_de_un_numero if d.estado != "borrador"]
    return emitidas[-1] if emitidas else None


def version_vigente_de_sustituido(conn: sqlite3.Connection, uuid_url: str) -> Deca | None:
    """``ultima_emitida`` del número de la versión ``sustituido`` con ese ``uuid_url`` (puede estar
    ``anulado``); None si la URL no es de una versión sustituida (desconocida, anulada, entregada…)."""
    fila = conn.execute("SELECT numero FROM decas WHERE uuid_url = ? AND estado = 'sustituido'", (uuid_url,)).fetchone()
    return ultima_emitida(versiones(conn, fila["numero"])) if fila is not None else None


def buscar(
    conn: sqlite3.Connection,
    *,
    desde: date | str | None = None,
    hasta: date | str | None = None,
    matricula: str | None = None,
    cargador_id: int | None = None,
    estado: EstadoDeca | None = None,
    conductor_id: int | None = None,
    limite: int = 200,
) -> list[Deca]:
    """Búsqueda para el histórico. ``matricula`` busca por fragmento en tractora o semirremolque;
    ``conductor_id`` devuelve los DeCA asignados a él o creados por él."""
    condiciones: list[str] = []
    params: list[Any] = []
    if desde:
        condiciones.append("fecha_transporte >= ?")
        params.append(str(desde))
    if hasta:
        condiciones.append("fecha_transporte <= ?")
        params.append(str(hasta))
    if matricula and (m := normalizar_matricula(matricula)):
        condiciones.append("(matricula_tractora LIKE ? OR matricula_semirremolque LIKE ?)")
        params += [f"%{m}%", f"%{m}%"]
    if cargador_id:
        condiciones.append("cargador_id = ?")
        params.append(cargador_id)
    if estado:
        condiciones.append("estado = ?")
        params.append(estado)
    if conductor_id:
        condiciones.append("(conductor_id = ? OR creado_por = ?)")
        params += [conductor_id, conductor_id]
    where = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""
    rows = conn.execute(
        f"SELECT * FROM decas {where} ORDER BY fecha_transporte DESC, id DESC LIMIT ?",
        (*params, limite),
    )
    return [Deca.from_row(r) for r in rows]


# Estados que cuentan para sugerir lugares: DeCA confirmados (borradores y anulados no aportan)
ESTADOS_SUGERENCIAS: tuple[EstadoDeca, ...] = ("generado", "en_ruta", "entregado", "sustituido")


def emitidos_del_dia(conn: sqlite3.Connection, dia: date, conductor_id: int | None = None) -> list[Deca]:
    """DeCA del día que son documentos (también anulados o entregados): lo que enseñan la web y el bot."""
    return [d for d in buscar(conn, desde=dia, hasta=dia, conductor_id=conductor_id)
            if d.estado not in ESTADOS_SIN_DOCUMENTO]


def del_conductor(conn: sqlite3.Connection, conductor_id: int, hoy: date) -> list[Deca]:
    """Lo que un conductor lleva entre manos, igual en la web y en el bot: sus DeCA emitidos de hoy (también
    anulados o entregados) y los que siguen abiertos (generados o en ruta) de cualquier otro día, por ejemplo
    uno de ayer sin cerrar o uno de mañana. Cronológico. Los borradores no: no son documentos."""
    de_hoy = emitidos_del_dia(conn, hoy, conductor_id)
    abiertos = [d for estado in ("generado", "en_ruta")
                for d in buscar(conn, estado=estado, conductor_id=conductor_id) if d.fecha_transporte != hoy]
    return sorted(de_hoy + abiertos, key=lambda d: (d.fecha_transporte, d.id))


def _lugares(conn: sqlite3.Connection, columna: str, limite: int) -> list[str]:
    """Valores distintos de ``envios.<columna>`` en DeCA confirmados, agrupando sin distinguir
    mayúsculas ni espacios de los extremos. Frecuencia = nº de DeCA distintos (por ``numero``, para
    que las versiones de un mismo DeCA no inflen la cuenta); a igualdad, el usado más recientemente.

    La grafía devuelta es la de la fila más reciente: SQLite toma las columnas sueltas de la fila que da
    el único ``MAX()`` del grupo. La clave del ``MAX`` es ``generado_en`` + id de la línea, porque
    ``generado_en`` va a segundos y dos DeCA del mismo segundo empatarían.
    """
    marcas = ", ".join("?" for _ in ESTADOS_SUGERENCIAS)
    rows = conn.execute(
        f"""SELECT trim(e.{columna}) AS valor,
                   COUNT(DISTINCT d.numero) AS veces,
                   MAX(d.generado_en || printf('%012d', e.id)) AS ultimo
            FROM envios e JOIN decas d ON d.id = e.deca_id
            WHERE d.estado IN ({marcas}) AND trim(e.{columna}) <> ''
            GROUP BY lower(trim(e.{columna}))
            ORDER BY veces DESC, ultimo DESC
            LIMIT ?""",
        (*ESTADOS_SUGERENCIAS, limite),
    )
    return [r["valor"] for r in rows]


def _destinos_fijos(fichero: Path) -> list[str]:
    """Columna ``destino`` del CSV exportado del sistema de gestión (se reemplaza entero). Sin fichero o sin
    esa cabecera, ``[]``."""
    try:
        with fichero.open(encoding="utf-8-sig", newline="") as f:
            lector = csv.DictReader(f)
            if "destino" not in (lector.fieldnames or []):
                log.warning("%s no tiene la columna «destino»: se ignora", fichero.name)
                return []
            return [(fila["destino"] or "").strip() for fila in lector]
    except FileNotFoundError:
        return []


def sugerencias_lugares(
    conn: sqlite3.Connection, limite: int = 50, fichero_destinos: Path | None = None,
) -> tuple[list[str], list[str]]:
    """(orígenes, destinos) ya usados en DeCA confirmados, para los ``<datalist>`` del formulario.
    Detrás de los destinos usados van los de ``fichero_destinos`` que no estén ya (sin distinguir
    mayúsculas ni espacios de los extremos)."""
    destinos = _lugares(conn, "destino", limite)
    if fichero_destinos is not None:
        vistos = {d.lower() for d in destinos}
        for d in _destinos_fijos(fichero_destinos):
            if d and d.lower() not in vistos:
                vistos.add(d.lower())
                destinos.append(d)
    return _lugares(conn, "origen", limite), destinos


def valores_conocidos(conn: sqlite3.Connection, fichero_destinos: Path) -> coherencia.Conocidos:
    """Orígenes, destinos y naturalezas de DeCA confirmados (más los destinos del CSV), para
    ``coherencia.revisar_envio``: por campo, clave normalizada → grafía usada más recientemente (la que se
    sugiere). Se agrupa por grafía en SQL y se normaliza en Python: ``lower()`` de SQLite no baja las tildes."""
    marcas = ", ".join("?" for _ in ESTADOS_SUGERENCIAS)

    def grafias(campo: str) -> list[str]:
        rows = conn.execute(
            f"""SELECT trim(e.{campo}) AS valor, MAX(d.generado_en || printf('%012d', e.id)) AS ultimo
                FROM envios e JOIN decas d ON d.id = e.deca_id
                WHERE d.estado IN ({marcas}) AND trim(e.{campo}) <> ''
                GROUP BY trim(e.{campo}) ORDER BY ultimo DESC""",
            ESTADOS_SUGERENCIAS,
        )
        return [r["valor"] for r in rows]

    extra = {"destino": _destinos_fijos(fichero_destinos)}
    return {c: coherencia.catalogo(grafias(c) + extra.get(c, [])) for c in coherencia.CAMPOS_TEXTO}


def instantanea(conn: sqlite3.Connection, deca_id: int) -> dict[str, Any]:
    """Estado completo (fila + envíos) para ``antes``/``despues`` de la auditoría."""
    datos = _deca(conn, deca_id).model_dump(mode="json")
    datos["envios"] = [e.model_dump(mode="json", exclude={"id", "deca_id"}) for e in _envios(conn, deca_id)]
    return datos


# ---------------------------------------------------------------- validación


# Longitud máxima de los textos de una línea de envío: una celda de miles de caracteres no cabe en una página
# del PDF y reportlab no lo puede generar (LayoutError)
MAX_TEXTO_ENVIO = 300
# Cotas contra errores de tecleo: más allá ya no es un dato posible (un 2062 por 2026 dejaría la URL pública sin
# retirar nunca; 1e308 kg sale como un número sin sentido). Hacia el pasado no hay cota: no hace daño.
MAX_DIAS_ADELANTO = 31
MAX_PESO_KG = 1_000_000  # 1.000 t: muy por encima de cualquier transporte especial
_TEXTOS_ENVIO = (("origen", "el origen"), ("destino", "el destino"), ("naturaleza", "la naturaleza"),
                 ("magnitud_alternativa", "la otra magnitud"), ("numero_albaran", "el nº de albarán"))


def _no_imprimible(texto: str | None) -> str:
    """Caracteres que la fuente del PDF (Helvetica, codificación WinAnsi/cp1252) no tiene y pintaría como «■»:
    fuera de cp1252 o de control (salvo el salto de línea de las observaciones)."""
    malos = []
    for c in texto or "":
        try:
            c.encode("cp1252")
        except UnicodeEncodeError:
            malos.append(c)
            continue
        if ord(c) < 32 and c not in "\n\r\t":
            malos.append(repr(c))
    return " ".join(dict.fromkeys(malos))


def validar_art6(deca: Deca, envios: list[Envio], cargador: Cargador | None) -> list[str]:
    """Datos mínimos del art. 6 de la Orden FOM/2861/2012. ``[]`` = se puede generar.

    ``cargador=None`` omite lo del cargador: la revisión de un formulario que no se pudo leer no sabe cuál es."""
    errores: list[str] = []
    if cargador is not None:
        if not (cargador.razon_social or "").strip():
            errores.append("Falta la razón social del cargador contractual")
        if not (cargador.nif or "").strip():
            errores.append("Falta el NIF del cargador contractual")
        if not (cargador.domicilio or "").strip():
            errores.append("Falta el domicilio del cargador contractual")

    if not (deca.transportista_razon_social or "").strip() or deca.transportista_razon_social == PLACEHOLDER:
        errores.append("Falta la razón social del transportista en la configuración")
    if not (deca.transportista_nif or "").strip() or deca.transportista_nif == PLACEHOLDER:
        errores.append("Falta el NIF del transportista en la configuración")
    if deca.transportista_domicilio == PLACEHOLDER:
        errores.append("Falta el domicilio del transportista en la configuración")

    if not (deca.matricula_tractora or "").strip():
        errores.append("Falta la matrícula del vehículo (tractora)")

    if not envios:
        errores.append("El DeCA necesita al menos un envío")
    for i, e in enumerate(envios, start=1):
        if not e.origen.strip():
            errores.append(f"Envío {i}: falta el lugar de origen")
        if not e.destino.strip():
            errores.append(f"Envío {i}: falta el lugar de destino")
        if not e.naturaleza.strip():
            errores.append(f"Envío {i}: falta la naturaleza de la mercancía")
        if not ((e.peso_kg is not None and 0 < e.peso_kg < math.inf) or (e.magnitud_alternativa or "").strip()):
            errores.append(f"Envío {i}: falta el peso (mayor que 0) u otra magnitud")
        elif e.peso_kg is not None and e.peso_kg > MAX_PESO_KG:
            errores.append(f"Envío {i}: un peso de más de 1.000 t no es posible; revisa la cifra")
        for campo, nombre in _TEXTOS_ENVIO:
            if len(getattr(e, campo) or "") > MAX_TEXTO_ENVIO:
                errores.append(f"Envío {i}: {nombre} supera los {MAX_TEXTO_ENVIO} caracteres")

    textos: list[tuple[str, str | None]] = [] if cargador is None else [
        ("razón social del cargador", cargador.razon_social), ("NIF del cargador", cargador.nif),
        ("domicilio del cargador", cargador.domicilio),
    ]
    textos += [
        ("razón social del transportista", deca.transportista_razon_social),
        ("NIF del transportista", deca.transportista_nif),
        ("domicilio del transportista", deca.transportista_domicilio),
        ("matrícula de la tractora", deca.matricula_tractora),
        ("matrícula del semirremolque", deca.matricula_semirremolque),
        ("autorización especial", deca.autorizacion_especial), ("observaciones", deca.observaciones),
        ("motivo del cambio", deca.motivo_cambio),
    ]
    for i, e in enumerate(envios, start=1):
        textos += [(f"envío {i}, {nombre}", getattr(e, campo)) for campo, nombre in
                   (("origen", "origen"), ("destino", "destino"), ("naturaleza", "naturaleza"),
                    ("magnitud_alternativa", "otra magnitud"), ("numero_albaran", "nº de albarán"))]
    for nombre, texto in textos:
        if malos := _no_imprimible(texto):
            errores.append(f"{nombre.capitalize()}: «{malos}» no se puede escribir en el PDF (cámbialo por letras sin"
                           " ese signo)")
    return errores


# ---------------------------------------------------------------- escritura interna


def _foto_permitida(conn: sqlite3.Connection, deca_id: int, foto_id: int, usuario: Usuario) -> bool:
    """La foto es de este DeCA (o de otra versión del mismo número), o la acaba de subir este usuario
    y aún no está ligada a ninguno. El ``foto_id`` llega del formulario: sin esto, cualquiera podría
    enlazar la foto de un albarán ajeno y verla a través de su propio DeCA."""
    return conn.execute(
        "SELECT 1 FROM fotos f WHERE f.id = ? AND ("
        " f.deca_id IN (SELECT id FROM decas WHERE numero = (SELECT numero FROM decas WHERE id = ?))"
        " OR (f.deca_id IS NULL AND f.subido_por = ?))",
        (foto_id, deca_id, usuario.id),
    ).fetchone() is not None


def _exigir_fichas(conn: sqlite3.Connection, cargador_id: int | None, conductor_id: int | None) -> None:
    """El cargador y el conductor llegan del formulario: uno que no existe es un error de validación, no un 500
    por la clave foránea."""
    errores = []
    if cargador_id is not None and not conn.execute("SELECT 1 FROM cargadores WHERE id = ?", (cargador_id,)).fetchone():
        errores.append("El cargador elegido no existe")
    if conductor_id is not None:
        fila = conn.execute("SELECT rol FROM usuarios WHERE id = ?", (conductor_id,)).fetchone()
        if fila is None:
            errores.append("El conductor elegido no existe")
        elif fila["rol"] != "conductor":
            errores.append("El usuario elegido no es conductor")
    if errores:
        raise ValidacionError(errores)


def _insertar_envios(conn: sqlite3.Connection, deca_id: int, form: DecaForm, usuario: Usuario) -> None:
    for i, e in enumerate(form.envios, start=1):
        if e.foto_id is not None and not _foto_permitida(conn, deca_id, e.foto_id, usuario):
            raise ValidacionError([f"Envío {i}: la foto {e.foto_id} no es de este DeCA"])
    for orden, e in enumerate(form.envios, start=1):
        conn.execute(
            "INSERT INTO envios (deca_id, orden, origen, destino, naturaleza, peso_kg, magnitud_alternativa, foto_id,"
            " numero_albaran, hora_carga) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (deca_id, orden, e.origen, e.destino, e.naturaleza, e.peso_kg, e.magnitud_alternativa, e.foto_id,
             e.numero_albaran, e.hora_carga),
        )
        if e.foto_id is not None:
            # La foto queda ligada al primer DeCA que la usa (para la purga a ``MESES_RETENCION`` meses).
            conn.execute("UPDATE fotos SET deca_id = ? WHERE id = ? AND deca_id IS NULL", (deca_id, e.foto_id))


def _transportista(settings: Settings) -> tuple[str, str, str]:
    return settings.empresa_razon_social, settings.empresa_nif, settings.empresa_domicilio


def _set(conn: sqlite3.Connection, deca_id: int, **campos: Any) -> None:
    asignaciones = ", ".join(f"{k} = ?" for k in campos)
    conn.execute(f"UPDATE decas SET {asignaciones} WHERE id = ?", (*campos.values(), deca_id))


def _exigir_estado(deca: Deca, permitidos: tuple[str, ...], accion: str) -> None:
    if deca.estado not in permitidos:
        raise TransicionInvalida(
            f"No se puede {accion} un DeCA en estado «{deca.estado}» (permitido: {', '.join(permitidos)})"
        )


def _borrar_ficheros(rutas: list[Path]) -> None:
    for r in rutas:
        try:
            r.unlink(missing_ok=True)
        except OSError:
            log.exception("No se pudo borrar %s tras un fallo", r)


def _componer_y_publicar(
    conn: sqlite3.Connection,
    settings: Settings,
    deca_id: int,
    creados: list[Path],
    sustituye_a: Deca | None = None,
) -> dict[str, Any]:
    """Renderiza, comprueba tamaño, archiva y publica. Devuelve los campos de PDF para la fila.

    Añade a ``creados`` cada fichero escrito para que el llamante lo borre si la transacción falla.
    """
    deca, envios, cargador = obtener(conn, deca_id)
    url = publicacion.url_publica(settings, deca.uuid_url)
    pdf = render_pdf(
        deca, envios, cargador, url, qr_png(url),
        creado_en=deca.creado_en, modificado_en=deca.modificado_en,
        sustituye_a=sustituye_a, zona=settings.zona_horaria,
    )
    if len(pdf) > TAMANO_MAX_PDF:
        raise DecaError(f"El PDF pesa {len(pdf)} bytes y supera el máximo de 5 MB")
    ruta = publicacion.ruta_archivo(settings, deca.numero, deca.version)
    if ruta.exists():
        rel = ruta.relative_to(settings.data_dir).as_posix()
        if conn.execute("SELECT 1 FROM decas WHERE ruta_pdf = ?", (rel,)).fetchone():
            raise DecaError(f"Ya existe el archivo {ruta.name}; no se sobrescribe")
        # Resto de una generación que murió antes del COMMIT (el número volvió a quedar libre):
        # se aparta, sin borrarlo, para no bloquear para siempre la emisión de ese número.
        apartado = ruta.with_name(f"{ruta.stem}.huerfano-{uuid.uuid4().hex[:8]}.pdf")
        ruta.rename(apartado)
        log.warning("PDF huérfano %s apartado como %s", ruta.name, apartado.name)
    creados.append(publicacion.archivar(settings, deca.numero, deca.version, pdf))
    creados.append(publicacion.publicar(settings, deca.uuid_url, pdf))
    return {
        "ruta_pdf": ruta.relative_to(settings.data_dir).as_posix(),
        "hash_pdf": hashlib.sha256(pdf).hexdigest(),
        "tamano_pdf": len(pdf),
    }


# ---------------------------------------------------------------- operaciones públicas


def crear_borrador(
    conn: sqlite3.Connection, form: DecaForm, usuario: Usuario, settings: Settings
) -> Deca:
    """Crea un borrador editable. El número definitivo se asigna al generar; ``generar`` refresca
    siempre los datos del transportista desde la configuración."""
    ahora = iso_utc(ahora_utc())
    razon, nif, domicilio = _transportista(settings)
    uid = str(uuid.uuid4())
    conductor_id = form.conductor_id
    if conductor_id is None and usuario.rol == "conductor":
        conductor_id = usuario.id
    with transaccion(conn):
        _exigir_fichas(conn, form.cargador_id, conductor_id)
        cur = conn.execute(
            "INSERT INTO decas (numero, version, uuid_url, cargador_id, transportista_razon_social,"
            " transportista_nif, transportista_domicilio, fecha_transporte, matricula_tractora,"
            " matricula_semirremolque, autorizacion_especial, observaciones, estado, conductor_id,"
            " creado_por, creado_en, modificado_en)"
            " VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'borrador', ?, ?, ?, ?)",
            (
                PREFIJO_BORRADOR + uid[:8], uid, form.cargador_id, razon, nif, domicilio,
                form.fecha_transporte.isoformat(), form.matricula_tractora, form.matricula_semirremolque,
                form.autorizacion_especial, form.observaciones, conductor_id, usuario.id, ahora, ahora,
            ),
        )
        deca_id = cur.lastrowid
        assert deca_id is not None
        _insertar_envios(conn, deca_id, form, usuario)
        auditoria.registrar(
            conn, deca_id=deca_id, accion="crear_borrador", usuario=usuario,
            antes=None, despues=instantanea(conn, deca_id),
        )
    return _deca(conn, deca_id)


def actualizar_borrador(
    conn: sqlite3.Connection, deca_id: int, form: DecaForm, usuario: Usuario,
    accion: str = "actualizar_borrador",
) -> Deca:
    """Edita in situ; solo vale para ``borrador``. Reemplaza todos los envíos.

    ``accion`` es la línea de auditoría: ``actualizar_borrador`` significa que una persona guardó el
    formulario (la web lo usa como señal de «cargador elegido»); el bot usa ``adjuntar_foto`` al
    completar el borrador con la foto siguiente de un álbum.
    """
    with transaccion(conn):
        deca = _deca(conn, deca_id)
        _exigir_estado(deca, ("borrador",), "editar")
        _exigir_fichas(conn, form.cargador_id, form.conductor_id)
        antes = instantanea(conn, deca_id)
        _set(
            conn, deca_id,
            cargador_id=form.cargador_id,
            fecha_transporte=form.fecha_transporte.isoformat(),
            matricula_tractora=form.matricula_tractora,
            matricula_semirremolque=form.matricula_semirremolque,
            autorizacion_especial=form.autorizacion_especial,
            observaciones=form.observaciones,
            conductor_id=form.conductor_id if form.conductor_id is not None else deca.conductor_id,
            modificado_en=iso_utc(ahora_utc()),
        )
        conn.execute("DELETE FROM envios WHERE deca_id = ?", (deca_id,))
        _insertar_envios(conn, deca_id, form, usuario)
        auditoria.registrar(
            conn, deca_id=deca_id, accion=accion, usuario=usuario,
            antes=antes, despues=instantanea(conn, deca_id),
        )
    return _deca(conn, deca_id)


def _clave_albaran(numero: str | None) -> str:
    return "".join((numero or "").split()).lower()


def _albaranes_ya_emitidos(conn: sqlite3.Connection, deca: Deca, envios: list[Envio]) -> list[str]:
    """Un albarán no puede estar en dos DeCA vivos: otra foto del mismo albarán (hash distinto) llegó a
    generar un segundo DeCA igual que el primero. Compara sin mayúsculas ni espacios; anulados y sustituidos
    no cuentan, ni las otras versiones del mismo ``numero``."""
    vivos = {
        _clave_albaran(f["numero_albaran"]): f["numero"]
        for f in conn.execute(
            "SELECT d.numero, x.numero_albaran FROM decas d JOIN envios x ON x.deca_id = d.id"
            " WHERE d.estado IN ('generado', 'en_ruta', 'entregado') AND d.numero <> ?"
            " AND x.numero_albaran IS NOT NULL",
            (deca.numero,),
        )
    }
    return [
        f"El albarán {e.numero_albaran} ya está en el DeCA {vivos[clave]}: no se emite otro. "
        "Quita esa línea o anula el anterior"
        for e in envios if (clave := _clave_albaran(e.numero_albaran)) in vivos
    ]


def _validar_emision(
    conn: sqlite3.Connection, deca: Deca, envios: list[Envio], cargador: Cargador, hoy: date,
) -> list[str]:
    """Art. 6 y, si está bien, que ningún albarán esté ya en otro DeCA vivo. Punto único de ``generar`` y
    ``modificar``: un camino nuevo que emita DeCA no se salta la guarda."""
    lejana = ([f"La fecha de transporte ({deca.fecha_transporte:%d/%m/%Y}) está a más de {MAX_DIAS_ADELANTO} días"
               " vista: revisa el año"] if deca.fecha_transporte > hoy + timedelta(days=MAX_DIAS_ADELANTO) else [])
    return (validar_art6(deca, envios, cargador) + _semirremolque_de_tractora(conn, deca) + lejana
            or _albaranes_ya_emitidos(conn, deca, envios))


def _semirremolque_de_tractora(conn: sqlite3.Connection, deca: Deca) -> list[str]:
    """Art. 6 g): en un conjunto articulado van las dos matrículas. Solo se sabe que lo es si la matrícula es de
    una tractora de la flota; un rígido o un vehículo fuera de la flota siguen pudiendo ir sin semirremolque."""
    if (deca.matricula_semirremolque or "").strip():
        return []
    fila = conn.execute(
        "SELECT tipo FROM vehiculos WHERE matricula = ?", (normalizar_matricula(deca.matricula_tractora),)
    ).fetchone()
    if fila is not None and fila["tipo"] == "tractora":
        return [f"La tractora {deca.matricula_tractora} necesita la matrícula del semirremolque (art. 6 g)"]
    return []


def generar(conn: sqlite3.Connection, settings: Settings, deca_id: int, usuario: Usuario) -> Deca:
    """Valida, numera, compone el PDF, lo archiva y publica y pasa a ``generado``.

    Transacción única: si algo falla, ROLLBACK y se borran los ficheros ya escritos.
    Lanza ``ValidacionError`` si falta algún dato del art. 6.
    """
    creados: list[Path] = []
    try:
        with transaccion(conn):
            deca = _deca(conn, deca_id)
            _exigir_estado(deca, ("borrador",), "generar")
            antes = instantanea(conn, deca_id)
            razon, nif, domicilio = _transportista(settings)
            ahora = ahora_utc()
            campos: dict[str, Any] = {
                "transportista_razon_social": razon,
                "transportista_nif": nif,
                "transportista_domicilio": domicilio,
                "modificado_en": iso_utc(ahora),
            }
            _set(conn, deca_id, **campos)
            deca, envios, cargador = obtener(conn, deca_id)
            errores = _validar_emision(conn, deca, envios, cargador, a_madrid(ahora, settings.zona_horaria).date())
            if deca.conductor_id is None:
                # No es dato del art. 6, pero sin conductor el DeCA no aparece en ninguna pantalla
                # ni llega por Telegram a quien conduce el camión.
                errores.append("Asigna el conductor que hará el transporte")
            if errores:
                raise ValidacionError(errores)
            if not deca.tiene_numero:
                _set(conn, deca_id, numero=siguiente_numero(conn, a_madrid(ahora, settings.zona_horaria).date()))
            _congelar_cargador(conn, deca_id, cargador)
            campos_pdf = _componer_y_publicar(conn, settings, deca_id, creados)
            _set(
                conn, deca_id, **campos_pdf,
                estado="generado", generado_en=iso_utc(ahora), url_activa=1,
            )
            auditoria.registrar(
                conn, deca_id=deca_id, accion="generar", usuario=usuario,
                antes=antes, despues=instantanea(conn, deca_id),
            )
            notificaciones.encolar_deca(conn, settings, deca_id, "generado")
    except BaseException:
        _borrar_ficheros(creados)
        raise
    log.info("DeCA %s generado", deca_id)
    return _deca(conn, deca_id)


def _retirar_copia_publica(settings: Settings, uuid_url: str) -> None:
    """Borra la copia pública tras el COMMIT; un fallo de disco no deshace el cambio de estado."""
    try:
        publicacion.desactivar(settings, uuid_url)
    except OSError:
        log.exception("No se pudo retirar la copia pública de %s", uuid_url)


def _transicion(
    conn: sqlite3.Connection, deca_id: int, usuario: Usuario | None, permitidos: tuple[str, ...],
    accion: str, verbo: str, **campos: Any,
) -> Deca:
    with transaccion(conn):
        deca = _deca(conn, deca_id)
        _exigir_estado(deca, permitidos, verbo)
        antes = instantanea(conn, deca_id)
        _set(conn, deca_id, **campos)
        auditoria.registrar(
            conn, deca_id=deca_id, accion=accion, usuario=usuario,
            antes=antes, despues=instantanea(conn, deca_id),
        )
    return _deca(conn, deca_id)


def marcar_en_ruta(conn: sqlite3.Connection, deca_id: int, usuario: Usuario) -> Deca:
    """Solo desde ``generado``: el PDF existe antes de que el camión arranque (Resolución 1º.2)."""
    ahora = iso_utc(ahora_utc())
    return _transicion(
        conn, deca_id, usuario, ("generado",), "en_ruta", "marcar en ruta",
        estado="en_ruta", en_ruta_en=ahora, modificado_en=ahora,
    )


def entregar_vencidos(conn: sqlite3.Connection, settings: Settings, ahora: datetime) -> int:
    """Da por entregados los DeCA en servicio creados hace ``dias_entrega_automatica`` días (fecha de Madrid)
    y retira su URL pública; el archivo se conserva ``MESES_RETENCION`` meses desde ahí. Si la fecha de transporte es
    posterior a la creación, cuenta desde ella.

    La empresa no marca la entrega a mano: todo se entrega (decisión del propietario, 2026-10-04; plazo de
    10 días desde la creación, 2026-10-10). Contar desde el día más tardío de los dos deja la URL activa
    más de 7 días tras el servicio (Resolución 3º.5). ``creado_en`` es el de la primera versión.
    """
    zona = settings.zona_horaria
    limite = a_madrid(ahora, zona).date() - timedelta(days=settings.dias_entrega_automatica)
    filas = [
        fila for fila in conn.execute(
            "SELECT id, uuid_url, fecha_transporte, creado_en FROM decas WHERE estado IN ('generado','en_ruta')"
        )
        if max(date.fromisoformat(fila["fecha_transporte"]), a_madrid(fila["creado_en"], zona).date()) <= limite
    ]
    momento = iso_utc(ahora)
    entregados = 0
    for fila in filas:
        try:
            _transicion(conn, fila["id"], None, ("generado", "en_ruta"), "entrega_automatica", "entregar",
                        estado="entregado", finalizado_en=momento, modificado_en=momento,
                        url_activa=0, url_desactivada_en=momento)
        except TransicionInvalida:  # anulado o modificado entre la consulta y la transacción
            continue
        _retirar_copia_publica(settings, fila["uuid_url"])
        entregados += 1
    return entregados


def anular(conn: sqlite3.Connection, settings: Settings, deca_id: int, motivo: str, usuario: Usuario) -> Deca:
    """Anula sin borrar filas ni el archivo. La copia pública se retira en el acto: un DeCA nulo
    no debe poder descargarse como válido desde su QR."""
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValidacionError(["El motivo de la anulación es obligatorio"])
    ahora = iso_utc(ahora_utc())
    previo = _deca(conn, deca_id)
    campos: dict[str, Any] = {
        "estado": "anulado", "motivo_cambio": motivo, "modificado_en": ahora, "finalizado_en": ahora,
        "url_activa": 0,
    }
    if previo.url_activa:
        campos["url_desactivada_en"] = ahora
    with transaccion(conn):
        anulado = _transicion(
            conn, deca_id, usuario, ESTADOS_ANULABLES, "anular", "anular", **campos,
        )
        if anulado.tiene_numero:  # un borrador anulado nunca llegó a nadie
            notificaciones.encolar_deca(conn, settings, deca_id, "anulado", motivo)
    _retirar_copia_publica(settings, anulado.uuid_url)
    return anulado


def modificar(
    conn: sqlite3.Connection, settings: Settings, deca_id: int, form: DecaForm, motivo: str, usuario: Usuario
) -> Deca:
    """Crea la versión N+1 ya generada y publicada; la anterior pasa a ``sustituido``.

    La nueva versión conserva ``numero``, ``creado_en`` (creación del documento) y ``estado``;
    ``modificado_en`` y ``generado_en`` son el momento de la modificación. La copia pública de la
    versión anterior se retira después del COMMIT (su archivo se conserva).
    """
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValidacionError(["El motivo de la modificación es obligatorio"])
    creados: list[Path] = []
    try:
        with transaccion(conn):
            anterior, _, _ = obtener(conn, deca_id)
            _exigir_estado(anterior, ESTADOS_MODIFICABLES, "modificar")
            antes = instantanea(conn, deca_id)
            razon, nif, domicilio = _transportista(settings)
            ahora = iso_utc(ahora_utc())
            _exigir_fichas(conn, form.cargador_id, form.conductor_id)
            conductor_id = form.conductor_id if form.conductor_id is not None else anterior.conductor_id
            uid = str(uuid.uuid4())
            cur = conn.execute(
                "INSERT INTO decas (numero, version, uuid_url, cargador_id, transportista_razon_social,"
                " transportista_nif, transportista_domicilio, fecha_transporte, matricula_tractora,"
                " matricula_semirremolque, autorizacion_especial, observaciones, estado, conductor_id,"
                " creado_por, creado_en, modificado_en, generado_en, en_ruta_en, url_activa,"
                " sustituye_a, motivo_cambio)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    anterior.numero, anterior.version + 1, uid, form.cargador_id, razon, nif, domicilio,
                    form.fecha_transporte.isoformat(), form.matricula_tractora, form.matricula_semirremolque,
                    form.autorizacion_especial, form.observaciones, anterior.estado, conductor_id,
                    usuario.id, iso_utc(anterior.creado_en), ahora, ahora,
                    iso_utc(anterior.en_ruta_en) if anterior.en_ruta_en else None,
                    anterior.id, motivo,
                ),
            )
            nuevo_id = cur.lastrowid
            assert nuevo_id is not None
            _insertar_envios(conn, nuevo_id, form, usuario)
            nuevo, envios, cargador = obtener(conn, nuevo_id)
            errores = _validar_emision(conn, nuevo, envios, cargador,
                                       a_madrid(ahora_utc(), settings.zona_horaria).date())
            if errores:
                raise ValidacionError(errores)
            _congelar_cargador(conn, nuevo_id, cargador)
            campos_pdf = _componer_y_publicar(conn, settings, nuevo_id, creados, sustituye_a=anterior)
            _set(conn, nuevo_id, **campos_pdf, url_activa=1)
            _set(
                conn, deca_id, estado="sustituido", sustituido_por=nuevo_id, url_activa=0,
                url_desactivada_en=ahora, modificado_en=ahora,
            )
            auditoria.registrar(
                conn, deca_id=deca_id, accion="sustituido", usuario=usuario,
                antes=antes, despues=instantanea(conn, deca_id),
            )
            auditoria.registrar(
                conn, deca_id=nuevo_id, accion="modificar", usuario=usuario,
                antes=antes, despues=instantanea(conn, nuevo_id),
            )
            notificaciones.encolar_deca(conn, settings, nuevo_id, "modificado", motivo)
    except BaseException:
        _borrar_ficheros(creados)
        raise
    _retirar_copia_publica(settings, anterior.uuid_url)
    log.info("DeCA %s v%s sustituido por id %s", anterior.numero, anterior.version, nuevo_id)
    return _deca(conn, nuevo_id)

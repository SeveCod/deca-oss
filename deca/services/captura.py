"""Captura de albaranes por foto: de los bytes de las imágenes a un borrador de DeCA precargado.

Es el pipeline que antes vivía en ``POST /decas/nuevo/foto`` y que ahora comparten la web y el bot de
Telegram: preparar la imagen → guardarla en ``fotos/AAAA/MM/<sha>.jpg`` (sin duplicar) →
fila ``fotos`` → extracción en paralelo → una línea de envío por foto → regla del vehículo habitual →
cargador sugerido por similitud → ``decas.crear_borrador`` → ``UPDATE fotos SET deca_id``.

Un DeCA por viaje (carga fraccionada, criterio del asesor 2026-10-05): cada foto es un albarán y da un
movimiento propio (origen, destino, naturaleza, peso y nº de albarán), hasta ``MAX_ALBARANES``. Cargador
y fecha son del DeCA entero y salen de la fusión de todas las lecturas.

Nunca se genera nada aquí: el borrador lo revisa y lo genera una persona en la app.

Regla del vehículo (esquema v2): si la tractora del borrador tiene cargador por defecto, ese cargador
gana a la sugerencia de la foto; si tiene destino por defecto, rellena las líneas sin destino leído
(nunca pisa el leído: decisión del propietario 2026-10-05).
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from deca.config import Settings, escribir_atomico
from deca.db import transaccion
from deca.extraccion import ExtraccionResult, extraer_campos, fusionar, preparar_imagen, qr_lector
from deca.extraccion.esquema import FALTA_CLAVE
from deca.models import Cargador, Deca, DecaForm, Envio, EnvioForm, Usuario, normalizar_nombre
from deca.services import auditoria, decas, fichas, publicacion
from deca.tiempo import a_madrid, ahora_iso, ahora_utc, fecha_leida, hoy_en, iso_utc

log = logging.getLogger("deca.captura")

UMBRAL_SIMILITUD = 0.6
MAX_ALBARANES = 5  # fotos por DeCA: una por albarán, un movimiento cada una
MINUTOS_ALBUM = 10  # ventana para adjuntar la foto de un álbum de Telegram a su borrador
# Tras un rechazo por QR ilegible, el siguiente intento de esa persona no se vuelve a comprobar
MINUTOS_QR_ILEGIBLE = 15

AVISO_SIN_CLAVE = "Sin clave de OpenRouter: la foto se adjunta sin lectura automática"


class CapturaError(Exception):
    """No se pudo crear el borrador (la web lo traduce a un aviso en ``/decas/nuevo``)."""


class SinCargadores(CapturaError):
    """No hay ningún cargador activo: ``decas.cargador_id`` es obligatorio."""


class FotoInvalida(CapturaError):
    """Ninguna de las imágenes se pudo abrir (formato no reconocido o fichero dañado)."""


class DemasiadosAlbaranes(CapturaError):
    """El DeCA ya tiene (o tendría) más de ``MAX_ALBARANES`` fotos de albarán."""


class FotoRepetida(CapturaError):
    """La foto ya está en el borrador (Telegram reenvía el update si el webhook no contestó a tiempo)."""


class QrIlegible(CapturaError):
    """Foto de un albarán que lleva el DeCA del cargador (el modelo ve el QR rotulado «DeCA», o casa con
    ``Settings.albaran_deca_papel_regex``) en la
    que el lector no descifró ninguna URL: foto borrosa, lejana o movida. Hay que repetirla, no generar otro DeCA.
    Solo se lanza cuando no queda ninguna foto válida; con varias, se descarta esa y el resto sigue."""


class QrIlegibleDecaPapel(QrIlegible):
    """Albarán de un cargador que emite su propio DeCA (``Settings.albaran_deca_papel_regex``) sin URL leída: su
    DeCA es el albarán en papel (decisión del propietario 2026-10-26). No se emite el nuestro ni se pide repetir
    la foto: el conductor guarda el original y lo entrega en oficina."""


# Texto al conductor, igual en la web y en el bot: no bloquea (no hay que repetir nada) ni ofrece «sin qr»
MENSAJE_QR_DECA_PAPEL = ("Este albarán lleva el DeCA del cargador y su QR no se ha podido leer. Guarda el albarán "
                         "original y entrégalo en oficina para archivarlo como DeCA. No se genera otro DeCA.")


# ---------------------------------------------------------------- utilidades de dominio


def hoy_madrid(settings: Settings) -> date:
    return hoy_en(settings.zona_horaria)


def sugerir_cargador(texto: str | None, cargadores: list[Cargador]) -> Cargador | None:
    """Cargador activo cuya razón social más se parece al texto leído (ratio ≥ 0,6), o None."""
    if not texto or not texto.strip():
        return None
    objetivo = normalizar_nombre(texto)
    mejor: tuple[float, Cargador] | None = None
    for c in cargadores:
        ratio = difflib.SequenceMatcher(None, objetivo, normalizar_nombre(c.razon_social)).ratio()
        if ratio >= UMBRAL_SIMILITUD and (mejor is None or ratio > mejor[0]):
            mejor = (ratio, c)
    return mejor[1] if mejor else None


@dataclass
class ReglaVehiculo:
    """Valores por defecto de un vehículo; vacíos si no hay vehículo, está de baja o no los tiene."""

    cargador_id: int | None = None
    destino: str | None = None
    semirremolque: str | None = None


def regla_vehiculo(conn: sqlite3.Connection, matricula: str | None) -> ReglaVehiculo:
    """Regla de la ficha del vehículo con esa matrícula (normalizada). Un cargador por defecto que
    esté de baja no se aplica."""
    if not matricula or not matricula.strip():
        return ReglaVehiculo()
    veh = fichas.obtener_vehiculo_por_matricula(conn, matricula)
    if veh is None or not veh.activo:
        return ReglaVehiculo()
    cargador_id = None
    if veh.cargador_defecto_id is not None and fichas.obtener_cargador(conn, veh.cargador_defecto_id).activo:
        cargador_id = veh.cargador_defecto_id
    return ReglaVehiculo(cargador_id=cargador_id, destino=veh.destino_defecto,
                         semirremolque=veh.semirremolque_defecto)


def form_inicial(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, cargador_id: int,
    fecha: date | None = None, envios: list[EnvioForm] | None = None,
) -> DecaForm:
    """Formulario de un borrador nuevo: vehículo habitual del usuario (con su regla), fecha de hoy si
    no se leyó otra y el usuario como conductor si lo es."""
    matricula = ""
    if usuario.vehiculo_habitual_id:
        matricula = fichas.obtener_vehiculo(conn, usuario.vehiculo_habitual_id).matricula
    # Regla del vehículo habitual: su cargador sustituye al provisional o al sugerido por la foto, y su
    # destino rellena las líneas sin destino leído, sin pisarlo nunca (siguen siendo editables)
    regla = regla_vehiculo(conn, matricula)
    if regla.cargador_id is not None:
        cargador_id = regla.cargador_id
    if regla.destino:
        envios = [e if e.destino else e.model_copy(update={"destino": regla.destino})
                  for e in (envios or [EnvioForm()])]
    return DecaForm(
        cargador_id=cargador_id,
        fecha_transporte=fecha or hoy_madrid(settings),
        matricula_tractora=matricula,
        matricula_semirremolque=regla.semirremolque,
        conductor_id=usuario.id if usuario.rol == "conductor" else None,
        envios=envios or [],
    )


def peso_leido(valor: str | None) -> float | None:
    if not valor:
        return None
    try:
        peso = float(valor.replace(",", "."))
    except ValueError:
        return None
    return peso if peso > 0 else None


# Línea leída por el modelo de respaldo (``ExtraccionResult.respaldo``): lo dicen el formulario y la respuesta del bot
AVISO_RESPALDO = "Leído con el modelo de respaldo: revisa todos los campos, también el nº de albarán"


def albaran_leido(valor: str | None) -> str | None:
    """Nº de albarán sin los espacios alrededor de la barra: el modelo lee «1 / 84992» donde el albarán dice
    «1/84992»."""
    return re.sub(r"\s*/\s*", "/", valor.strip()) or None if valor else None


def envio_de_lectura(res: ExtraccionResult | None, foto_id: int) -> EnvioForm:
    """La línea de envío (movimiento) que da la foto de un albarán; vacía si no se pudo leer."""
    if res is None or res.error is not None:
        return EnvioForm(foto_id=foto_id)
    return EnvioForm(
        origen=res.origen.valor or "", destino=res.destino.valor or "", naturaleza=res.naturaleza.valor or "",
        peso_kg=peso_leido(res.peso_kg.valor), numero_albaran=albaran_leido(res.numero_albaran.valor),
        hora_carga=res.hora_carga.valor, foto_id=foto_id,
    )


def lecturas_por_foto(conn: sqlite3.Connection, deca_id: int) -> dict[int, ExtraccionResult | None]:
    """Lectura de cada foto del borrador por ``foto_id``, en orden (None si la foto no se leyó). Da la
    confianza de cada línea de envío; ``fusion_de`` saca de ella la del DeCA entero."""
    filas = conn.execute(
        "SELECT id, extraccion_json FROM fotos WHERE deca_id = ? ORDER BY id", (deca_id,)
    ).fetchall()
    return {int(f[0]): ExtraccionResult.model_validate_json(f[1]) if f[1] else None for f in filas}


def fusion_de(lecturas: dict[int, ExtraccionResult | None]) -> ExtraccionResult | None:
    """Fusión de las lecturas (None si ninguna foto se leyó): datos del DeCA entero, cargador y fecha."""
    leidas = [r for r in lecturas.values() if r is not None]
    return fusionar(leidas) if leidas else None


def _a_form(envio: Envio) -> EnvioForm:
    """Un envío guardado como línea de formulario (para volver a guardarlo junto a otros)."""
    return EnvioForm.model_validate(envio.model_dump(include=set(EnvioForm.model_fields)))


def extraccion_de_fotos(conn: sqlite3.Connection, deca_id: int) -> ExtraccionResult | None:
    """Resultado fusionado de las fotos del borrador (None si no hay lectura)."""
    return fusion_de(lecturas_por_foto(conn, deca_id))


def ultima_foto(conn: sqlite3.Connection, deca_id: int) -> int:
    """Id de la última foto del borrador (0 si no hay): el formulario la lleva para ``guardar_formulario``."""
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM fotos WHERE deca_id = ?", (deca_id,)).fetchone()[0])


def guardar_formulario(
    conn: sqlite3.Connection, deca_id: int, form: DecaForm, usuario: Usuario, ultima: int | None,
) -> int:
    """Guarda el formulario de una persona sin perder los albaranes que el bot añadió mientras editaba.

    ``ultima`` es la última foto que había al pintar el formulario: las líneas de fotos posteriores que el
    formulario no trae nunca las vio, así que se añaden al final en vez de borrarse. Una línea de una foto
    que sí veía y quitó a propósito no vuelve. Sin ``ultima`` (formulario anterior al campo) no se añade
    nada. Devuelve cuántas se añadieron (la web no genera si hay)."""
    with transaccion(conn):
        en_form = {e.foto_id for e in form.envios if e.foto_id is not None}
        _, envios, _ = decas.obtener(conn, deca_id)
        nuevas = [_a_form(e) for e in envios
                  if ultima is not None and e.foto_id is not None and e.foto_id > ultima
                  and e.foto_id not in en_form]
        decas.actualizar_borrador(conn, deca_id, form.model_copy(update={"envios": [*form.envios, *nuevas]}),
                                  usuario)
    if nuevas:
        log.info("Borrador %s: %d albarán(es) añadido(s) mientras se editaba, conservados", deca_id, len(nuevas))
    return len(nuevas)


def editado_por_persona(conn: sqlite3.Connection, deca_id: int) -> bool:
    """Alguien guardó el formulario del borrador (línea ``actualizar_borrador`` en la auditoría)."""
    return any(a["accion"] == "actualizar_borrador" for a in auditoria.listar(conn, deca_id))


# ---------------------------------------------------------------- pipeline de fotos


@dataclass
class _Foto:
    jpeg: bytes  # preparada (≤ 2000 px); se escribe en disco al insertar su fila, no antes
    sha256: str
    ruta_rel: str
    sin_url: bool = False  # el lector no descifró ninguna URL en la original (ver ``_qr_ilegible``)
    qr_deca_papel: bool = False  # el lector descifró un QR que casa con ``albaran_deca_papel_regex``


def _foto(settings: Settings, jpeg: bytes) -> _Foto:
    sha = hashlib.sha256(jpeg).hexdigest()
    ahora = a_madrid(ahora_utc(), settings.zona_horaria)
    return _Foto(jpeg=jpeg, sha256=sha, ruta_rel=f"fotos/{ahora:%Y}/{ahora:%m}/{sha}.jpg")


def _preparar(settings: Settings, imagenes: list[bytes], avisos: list[str]) -> list[_Foto]:
    fotos: list[_Foto] = []
    for i, datos in enumerate(imagenes, start=1):
        try:
            foto = _foto(settings, preparar_imagen(datos))
        except ValueError as e:
            log.info("Imagen %d descartada: %s", i, e)
            avisos.append(f"Imagen {i} descartada: {e}")
            continue
        if any(f.sha256 == foto.sha256 for f in fotos):  # la misma foto dos veces: un solo movimiento
            avisos.append(f"Imagen {i} repetida: no se añade otra vez")
            continue
        textos = qr_lector.textos_en_foto(datos)
        foto.sin_url = not any(qr_lector.es_url(t) for t in textos)
        patron = settings.deca_papel
        foto.qr_deca_papel = patron is not None and any(patron.search(t) for t in textos)
        fotos.append(foto)
    return fotos


def es_albaran_deca_papel(settings: Settings, res: ExtraccionResult) -> bool:
    """El nº de albarán leído casa con ``albaran_deca_papel_regex`` (sin regex, nunca)."""
    patron = settings.deca_papel
    return patron is not None and res.numero_albaran.valor is not None \
        and patron.search(res.numero_albaran.valor) is not None


def _de_deca_papel(settings: Settings, foto: _Foto, res: ExtraccionResult | None) -> bool:
    """Por el nº de albarán leído o por otro QR de la foto que sí descifra el lector (p. ej. uno del propio
    albarán con su número), aunque el modelo lea mal el nº."""
    return foto.qr_deca_papel or (res is not None and es_albaran_deca_papel(settings, res))


def _qr_ilegible(settings: Settings, foto: _Foto, res: ExtraccionResult | None, comprobar_qr: bool) -> bool:
    """El modelo ve el QR rotulado «DeCA» en una foto en la que el lector no descifró ninguna URL. Los demás QR
    no cuentan (decisión del propietario 2026-10-15): uno que solo identifica el albarán no es «DeCA» ilegible
    (``_de_deca_papel``). Un albarán que casa con ``albaran_deca_papel_regex`` sin URL leída es ilegible aunque
    el modelo no vea el QR y aunque no se compruebe (segundo intento, casilla, «sin qr»): decisión del
    propietario 2026-10-22, con ese cargador hay un solo DeCA, el suyo (desde 2026-10-26, el albarán en papel)."""
    if not foto.sin_url:
        return False
    return _de_deca_papel(settings, foto, res) or (res is not None and comprobar_qr and res.tiene_qr_deca)


def _error_qr(settings: Settings, fotos: list[_Foto], lecturas: list[ExtraccionResult | None]) -> QrIlegible:
    """El error de una tanda rechazada: el de «vale el papel» si alguna de las fotos rechazadas lo es."""
    if any(_de_deca_papel(settings, f, r) for f, r in zip(fotos, lecturas, strict=True)):
        return QrIlegibleDecaPapel("Albarán con DeCA del cargador sin URL del QR «DeCA»")
    return QrIlegible("Se ve el QR «DeCA» en la foto pero no se lee")


def _comprobar_qr(conn: sqlite3.Connection, usuario: Usuario, comprobar_qr: bool) -> bool:
    """Decide si esta subida pasa por el control de QR ilegible. Un segundo intento de la misma persona
    dentro de ``MINUTOS_QR_ILEGIBLE`` tras un rechazo sigue sin comprobar el QR (repetir la misma foto no
    lo arregla y el conductor se quedaba atascado); queda en la auditoría como ``qr_sin_comprobar``."""
    if not comprobar_qr:
        return False
    desde = iso_utc(ahora_utc() - timedelta(minutes=MINUTOS_QR_ILEGIBLE))
    previo = conn.execute(
        "SELECT 1 FROM auditoria WHERE accion = 'qr_ilegible' AND usuario_id = ? AND fecha_hora >= ? LIMIT 1",
        (usuario.id, desde),
    ).fetchone()
    if previo is None:
        return True
    log.warning("QR ilegible repetido por %s: se sigue sin comprobar el QR", usuario.usuario)
    auditoria.registrar(conn, deca_id=None, accion="qr_sin_comprobar", usuario=usuario, antes=None, despues=None)
    return False


def _guardar_rechazadas(settings: Settings, fotos: list[_Foto]) -> list[str]:
    """Guarda las fotos rechazadas en ``rechazadas/`` (no en ``fotos/``: sin fila ni DeCA) para ver por qué el
    lector no descifró el QR. Es diagnóstico: si falla el disco, el rechazo sigue. Devuelve los hash guardados."""
    guardadas: list[str] = []
    try:
        settings.rechazadas_dir.mkdir(parents=True, exist_ok=True)
        for foto in fotos:
            (settings.rechazadas_dir / f"{foto.sha256}.jpg").write_bytes(foto.jpeg)
            guardadas.append(foto.sha256)
    except OSError:
        log.warning("No se pudo guardar una foto rechazada para diagnóstico", exc_info=True)
    return guardadas


def guardar_originales(settings: Settings, subidas: list[bytes]) -> int:
    """Guarda la foto tal como llega (sin reducir) en ``originales/`` mientras haya menos de
    ``Settings.originales_max``; con 0 no hace nada. Es medición: si falla el disco, la subida sigue.
    Devuelve cuántas guardó."""
    if settings.originales_max <= 0:
        return 0
    guardadas = 0
    try:
        settings.originales_dir.mkdir(parents=True, exist_ok=True)
        hay = sum(1 for _ in settings.originales_dir.glob("*.img"))
        for datos in subidas:
            if hay + guardadas >= settings.originales_max:
                break
            destino = settings.originales_dir / f"{hashlib.sha256(datos).hexdigest()}.img"
            if not destino.exists():
                destino.write_bytes(datos)
                guardadas += 1
    except OSError:
        log.warning("No se pudo guardar una foto original para medición", exc_info=True)
    return guardadas


def _registrar_qr_ilegible(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, error: QrIlegible, fotos: list[_Foto],
) -> None:
    """El de «vale el papel» queda como ``qr_ilegible_deca_papel``: no tiene escape y no abre la ventana de
    ``_comprobar_qr`` (si no, el siguiente albarán de otro cargador pasaría sin comprobar). Los hash de las fotos
    guardadas quedan en la auditoría (los ficheros se purgan a los 14 días)."""
    accion = "qr_ilegible_deca_papel" if isinstance(error, QrIlegibleDecaPapel) else "qr_ilegible"
    auditoria.registrar(conn, deca_id=None, accion=accion, usuario=usuario, antes=None,
                        despues={"fotos": _guardar_rechazadas(settings, fotos)})


def _descartar_qr_ilegibles(
    settings: Settings, fotos: list[_Foto], resultados: list[ExtraccionResult | None], comprobar_qr: bool,
) -> tuple[list[_Foto], list[ExtraccionResult | None], int, int]:
    """Quita las fotos con QR ilegible (no se genera con ellas) y devuelve ``(fotos, lecturas, a repetir,
    con DeCA del cargador en papel)``; ``QrIlegible`` si no queda ninguna (decisión del propietario 2026-10-09:
    una foto borrosa no tira la tanda entera)."""
    validas: list[tuple[_Foto, ExtraccionResult | None]] = []
    descartadas: list[tuple[_Foto, ExtraccionResult | None]] = []
    for f, r in zip(fotos, resultados, strict=True):
        (descartadas if _qr_ilegible(settings, f, r, comprobar_qr) else validas).append((f, r))
    if not validas:
        raise _error_qr(settings, fotos, resultados)
    papel = sum(_de_deca_papel(settings, f, r) for f, r in descartadas)
    return [f for f, _ in validas], [r for _, r in validas], len(descartadas) - papel, papel


def _extraer(settings: Settings, fotos: list[_Foto], plazo: float | None) -> list[ExtraccionResult | None]:
    if not settings.openrouter_api_key:
        return [None] * len(fotos)
    # En paralelo y con el mismo plazo para todas: nginx corta la petición entera a 90 s
    with ThreadPoolExecutor(max_workers=MAX_ALBARANES) as pool:
        return list(pool.map(lambda foto: extraer_campos(foto.jpeg, settings, plazo=plazo), fotos))


def _leer(
    settings: Settings, imagenes: list[bytes], plazo: float | None,
) -> tuple[list[_Foto], list[ExtraccionResult | None], list[str]]:
    """Prepara y lee las imágenes: ``(fotos, lecturas, avisos)``. ``FotoInvalida`` si no vale ninguna."""
    avisos: list[str] = []
    t0 = time.monotonic()
    fotos = _preparar(settings, imagenes, avisos)
    if not fotos:
        raise FotoInvalida(avisos[0] if avisos else "No hay imágenes")
    t1 = time.monotonic()
    resultados = _extraer(settings, fotos, plazo)
    log.info("Fases de lectura: preparar+QR=%d ms, extraer=%d ms (%d foto(s))",
             (t1 - t0) * 1000, (time.monotonic() - t1) * 1000, len(fotos))
    return fotos, resultados, avisos


def _insertar_fotos(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, fotos: list[_Foto],
    resultados: list[ExtraccionResult | None], media_group: str | None, deca_id: int | None = None,
) -> list[int]:
    """Escribe cada JPEG (si no existía: se comparte por hash) e inserta su fila. Es el único sitio que
    toca ``fotos/``: una foto rechazada antes (QR ilegible, repetida, borrador ya generado) no deja fichero."""
    ids: list[int] = []
    for foto, res in zip(fotos, resultados, strict=True):
        destino = settings.data_dir / foto.ruta_rel
        if not destino.exists():  # atómico: uno truncado (disco lleno) se reutilizaría en cada subida
            escribir_atomico(destino, foto.jpeg, publicacion.MODO_PRIVADO)
        cur = conn.execute(
            "INSERT INTO fotos (deca_id, ruta, sha256, subido_por, subido_en, modelo, extraccion_json,"
            " telegram_media_group) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (deca_id, foto.ruta_rel, foto.sha256, usuario.id, ahora_iso(),
             res.modelo if res else None, res.model_dump_json() if res else None, media_group),
        )
        assert cur.lastrowid is not None
        ids.append(cur.lastrowid)
    return ids


def _avisos_lectura(settings: Settings, resultados: list[ExtraccionResult | None]) -> list[str]:
    if not settings.openrouter_api_key:
        return [AVISO_SIN_CLAVE]
    varias = len(resultados) > 1
    return [f"No se pudo leer la foto{f' {i}' if varias else ''}: {r.error}"
            for i, r in enumerate(resultados, start=1) if r is not None and r.error]


@dataclass
class ResultadoCaptura:
    """Lo que devuelve la captura: el borrador, la lectura (la de la foto añadida, o la fusión si se
    subieron varias a la vez), las fotos del borrador y los avisos.

    ``cargador`` es el que lleva el borrador cuando hay motivo para mostrarlo (``origen_cargador``:
    ``"regla"`` del vehículo, elegido por una ``"persona"`` en la app o sugerido por la ``"foto"``, con
    ``confianza_cargador`` de la fusión de todas las lecturas); None si queda el provisional.
    """

    borrador: Deca
    resultado: ExtraccionResult
    fotos: list[int]
    avisos: list[str] = field(default_factory=list)
    cargador: Cargador | None = None
    origen_cargador: Literal["regla", "persona", "foto"] | None = None
    confianza_cargador: str = "baja"
    destino_regla: bool = False
    qr_ilegibles: int = 0  # fotos descartadas por un QR a la vista que no se lee (hay que repetirlas)
    deca_papel: int = 0  # albaranes con DeCA del cargador sin QR leído: fuera del borrador, su DeCA es el papel


def _describir_cargador(
    conn: sqlite3.Connection, borrador: Deca, lectura: ExtraccionResult | None, fusion: ExtraccionResult | None,
) -> tuple[Cargador | None, Literal["regla", "persona", "foto"] | None, bool]:
    regla = regla_vehiculo(conn, borrador.matricula_tractora)
    if regla.cargador_id is not None and borrador.cargador_id == regla.cargador_id:
        cargador: Cargador | None = fichas.obtener_cargador(conn, regla.cargador_id)
        origen: Literal["regla", "persona", "foto"] | None = "regla"
    elif editado_por_persona(conn, borrador.id):
        # La foto ya no cambia el cargador: se anuncia el que eligió la persona, no la sugerencia
        cargador, origen = fichas.obtener_cargador(conn, borrador.cargador_id), "persona"
    else:
        cargador, origen = None, None
        if fusion is not None and fusion.error is None:
            cargador = sugerir_cargador(fusion.cargador_texto.valor, fichas.listar_cargadores(conn))
            origen = "foto" if cargador else None
    _, envios, _ = decas.obtener(conn, borrador.id)
    # La última línea es la de la foto que se acaba de añadir; si su foto leyó destino, es el leído aunque
    # coincida con el de la regla
    leyo_destino = lectura is not None and lectura.error is None and bool(lectura.destino.valor)
    destino_regla = (bool(regla.destino) and bool(envios) and envios[-1].destino == regla.destino
                     and not leyo_destino)
    return cargador, origen, destino_regla


def _resultado(
    conn: sqlite3.Connection, settings: Settings, borrador: Deca, lectura: ExtraccionResult | None,
    fusion: ExtraccionResult | None, fotos: list[int], avisos: list[str], qr_ilegibles: int = 0,
    deca_papel: int = 0,
) -> ResultadoCaptura:
    cargador, origen, destino_regla = _describir_cargador(conn, borrador, lectura, fusion)
    return ResultadoCaptura(
        borrador=borrador,
        resultado=lectura or ExtraccionResult.vacio(error=FALTA_CLAVE, modelo=settings.openrouter_model),
        fotos=fotos, avisos=avisos, cargador=cargador, origen_cargador=origen, destino_regla=destino_regla,
        confianza_cargador=fusion.cargador_texto.confianza if fusion is not None and fusion.error is None
        else "baja", qr_ilegibles=qr_ilegibles, deca_papel=deca_papel,
    )


def crear_borrador_desde_fotos(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, imagenes: list[bytes],
    media_group: str | None = None, comprobar_qr: bool = True, plazo: float | None = None,
) -> ResultadoCaptura:
    """Crea un borrador precargado con lo leído en las fotos: 1..``MAX_ALBARANES`` albaranes del mismo
    viaje, una línea de envío por foto (en el orden en que llegan).

    ``media_group`` (álbum de Telegram) se guarda en ``fotos.telegram_media_group``. Con ``comprobar_qr``,
    una foto en la que el lector no descifra ningún QR pero el modelo ve uno se descarta (hay que repetirla,
    no duplicar el DeCA del cargador): cuenta en ``qr_ilegibles`` y el resto forma el borrador; si no queda
    ninguna, ``QrIlegible`` y no hay borrador. Quien llama lo desactiva cuando la persona dice que ese QR no
    es un DeCA. ``plazo`` (``openrouter.plazo_lectura``, fijado al recibir la petición) acota la lectura.
    Lanza ``SinCargadores`` si no hay cargador activo, ``DemasiadosAlbaranes`` si llegan más de
    ``MAX_ALBARANES`` y ``FotoInvalida`` si ninguna imagen se pudo abrir. Los fallos de lectura no
    impiden el borrador: van a ``avisos`` y su línea queda vacía para rellenarla a mano.
    """
    if len(imagenes) > MAX_ALBARANES:
        raise DemasiadosAlbaranes(f"Máximo {MAX_ALBARANES} albaranes por DeCA")
    activos = fichas.listar_cargadores(conn)
    if not activos:
        raise SinCargadores("No hay cargadores activos")
    comprobar = _comprobar_qr(conn, usuario, comprobar_qr)
    fotos, resultados, avisos = _leer(settings, imagenes, plazo)
    try:
        fotos, resultados, qr_ilegibles, deca_papel = _descartar_qr_ilegibles(
            settings, fotos, resultados, comprobar)
    except QrIlegible as e:
        _registrar_qr_ilegible(conn, settings, usuario, e, fotos)
        raise
    foto_ids = _insertar_fotos(conn, settings, usuario, fotos, resultados, media_group)
    avisos += _avisos_lectura(settings, resultados)

    leidos = [r for r in resultados if r is not None]
    fusion = fusionar(leidos) if leidos else None
    cargador = activos[0]
    fecha: date | None = None
    envios = [envio_de_lectura(r, foto_id) for r, foto_id in zip(resultados, foto_ids, strict=True)]
    if fusion is not None and fusion.error is None:
        cargador = sugerir_cargador(fusion.cargador_texto.valor, activos) or activos[0]
        fecha = fecha_leida(fusion.fecha.valor)
    elif fusion is not None:
        log.info("Extracción fallida para %d foto(s): %s", len(fotos), fusion.error)

    borrador = decas.crear_borrador(
        conn, form_inicial(conn, settings, usuario, cargador.id, fecha, envios), usuario, settings=settings
    )
    conn.execute(
        f"UPDATE fotos SET deca_id = ? WHERE id IN ({','.join('?' * len(foto_ids))})",
        (borrador.id, *foto_ids),
    )
    log.info("Borrador %s creado desde %d foto(s) por %s", borrador.id, len(fotos), usuario.usuario)
    return _resultado(conn, settings, borrador, fusion, fusion, foto_ids, avisos, qr_ilegibles, deca_papel)


# ---------------------------------------------------------------- álbumes de Telegram


def borrador_de_album(conn: sqlite3.Connection, usuario: Usuario, media_group: str) -> int | None:
    """Borrador del usuario, creado hace menos de ``MINUTOS_ALBUM``, cuya primera foto es de ese álbum."""
    limite = iso_utc(ahora_utc() - timedelta(minutes=MINUTOS_ALBUM))
    fila = conn.execute(
        "SELECT d.id FROM decas d JOIN fotos f ON f.id = (SELECT MIN(id) FROM fotos WHERE deca_id = d.id)"
        " WHERE d.estado = 'borrador' AND d.creado_por = ? AND d.creado_en >= ?"
        " AND f.telegram_media_group = ? ORDER BY d.id DESC LIMIT 1",
        (usuario.id, limite, media_group),
    ).fetchone()
    return int(fila[0]) if fila else None


def _valor(fusion: ExtraccionResult | None, campo: str) -> str | None:
    if fusion is None or fusion.error is not None:
        return None
    valor: str | None = getattr(fusion, campo).valor
    return valor


def _comprobar_hueco(conn: sqlite3.Connection, deca_id: int) -> None:
    # Cuentan los albaranes que siguen siendo una línea: la foto de una línea quitada a mano deja hueco
    n = int(conn.execute("SELECT COUNT(DISTINCT foto_id) FROM envios WHERE deca_id = ? AND foto_id IS NOT NULL",
                         (deca_id,)).fetchone()[0])
    if n >= MAX_ALBARANES:
        raise DemasiadosAlbaranes(f"El borrador ya tiene {MAX_ALBARANES} albaranes")


def _comprobar_repetida(conn: sqlite3.Connection, deca_id: int, foto: _Foto) -> None:
    if conn.execute("SELECT 1 FROM fotos WHERE deca_id = ? AND sha256 = ?", (deca_id, foto.sha256)).fetchone():
        raise FotoRepetida(f"La foto ya está en el borrador {deca_id}")


def adjuntar_foto_a_borrador(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, deca_id: int, imagen: bytes,
    media_group: str | None = None, comprobar_qr: bool = True,
) -> ResultadoCaptura:
    """Añade el albarán de una foto a un borrador existente (siguiente foto de un álbum) como una línea
    de envío nueva; la regla de destino del vehículo solo rellena el destino si no se leyó.

    Las líneas que ya había no se tocan. Cargador y fecha se vuelven a fusionar con todas las lecturas
    solo si nadie ha guardado el formulario (``actualizar_borrador`` en la auditoría) y sin pisar la
    regla del vehículo. La auditoría lo registra como ``adjuntar_foto`` para no confundirlo con una
    edición humana. ``DemasiadosAlbaranes`` si el borrador ya tiene ``MAX_ALBARANES`` fotos y
    ``FotoRepetida`` si esa misma foto ya está en él; ``QrIlegible`` como en ``crear_borrador_desde_fotos``.
    """
    _comprobar_hueco(conn, deca_id)  # antes de leer: no gastar una llamada a OpenRouter
    anterior = extraccion_de_fotos(conn, deca_id)
    avisos: list[str] = []
    comprobar = _comprobar_qr(conn, usuario, comprobar_qr)
    fotos = _preparar(settings, [imagen], avisos)
    if not fotos:
        raise FotoInvalida(avisos[0] if avisos else "No hay imágenes")
    _comprobar_repetida(conn, deca_id, fotos[0])  # también antes de leer
    resultados = _extraer(settings, fotos, None)
    if _qr_ilegible(settings, fotos[0], resultados[0], comprobar):
        error = _error_qr(settings, fotos, resultados)
        _registrar_qr_ilegible(conn, settings, usuario, error, fotos)
        raise error
    # Insertar la foto y rehacer el borrador van juntos y solo si sigue en borrador: oficina pudo
    # generarlo mientras se leía esta foto (la foto no puede acabar ligada a un DeCA ya generado).
    with transaccion(conn):
        if decas.obtener(conn, deca_id)[0].estado != "borrador":
            raise decas.TransicionInvalida(f"El DeCA {deca_id} ya no es un borrador")
        _comprobar_hueco(conn, deca_id)
        _comprobar_repetida(conn, deca_id, fotos[0])
        foto_ids = _insertar_fotos(conn, settings, usuario, fotos, resultados, media_group, deca_id=deca_id)
        avisos += _avisos_lectura(settings, resultados)
        nueva = extraccion_de_fotos(conn, deca_id)

        deca, envios, _ = decas.obtener(conn, deca_id)
        humano = editado_por_persona(conn, deca_id)
        regla = regla_vehiculo(conn, deca.matricula_tractora)

        linea = envio_de_lectura(resultados[0], foto_ids[0])
        if regla.destino and not linea.destino:
            linea = linea.model_copy(update={"destino": regla.destino})

        fecha = deca.fecha_transporte
        fecha_nueva = fecha_leida(_valor(nueva, "fecha"))
        fecha_previa = fecha_leida(_valor(anterior, "fecha"))
        if fecha_nueva is not None and not humano and (fecha_previa is None or fecha == fecha_previa):
            fecha = fecha_nueva

        cargador_id = deca.cargador_id
        if not humano and regla.cargador_id is None:
            sugerido = sugerir_cargador(_valor(nueva, "cargador_texto"), fichas.listar_cargadores(conn))
            if sugerido is not None:
                cargador_id = sugerido.id

        previas = [_a_form(e) for e in envios]
        form = DecaForm(
            cargador_id=cargador_id, fecha_transporte=fecha, matricula_tractora=deca.matricula_tractora,
            matricula_semirremolque=deca.matricula_semirremolque,
            autorizacion_especial=deca.autorizacion_especial, observaciones=deca.observaciones,
            conductor_id=deca.conductor_id, envios=[*previas, linea],
        )
        deca = decas.actualizar_borrador(conn, deca_id, form, usuario, accion="adjuntar_foto")
    todas = [int(f[0]) for f in conn.execute("SELECT id FROM fotos WHERE deca_id = ? ORDER BY id", (deca_id,))]
    log.info("Albarán %d añadido al borrador %s por %s", len(todas), deca_id, usuario.usuario)
    return _resultado(conn, settings, deca, resultados[0], nueva, todas, avisos)

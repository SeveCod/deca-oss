"""DeCA emitidos por terceros: importar el PDF de la URL de su QR, validarlo, guardar copia.

La empresa no los genera: conserva la copia ``MESES_RETENCION`` meses (Resolución 2º.4, Orden art. 9) y se los enseña al
conductor. El PDF del tercero nunca se modifica ni se regenera; si tiene errores, oficina pide la
corrección al emisor y se importa su nueva versión. Los datos son lo leído del texto del PDF.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import socket
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpcore
import httpx

from deca.config import Settings, escribir_atomico
from deca.db import transaccion
from deca.extraccion import LecturaTercero, leer_deca_tercero, qr_lector
from deca.extraccion.pdf_texto import texto_y_metadatos
from deca.models import Comprobacion, DecaTercero, Usuario, normalizar_matricula, normalizar_nif, normalizar_nombre
from deca.services import auditoria, fichas, notificaciones, publicacion, validacion_terceros
from deca.services.decas import NoEncontrado
from deca.tiempo import a_madrid, ahora_utc, fecha_leida, hoy_en, iso_utc

log = logging.getLogger(__name__)

MAX_BYTES_PDF = 6 * 1024 * 1024  # la Resolución limita el DeCA a 5 MB: algo de margen para avisar, no rechazar
MAX_REDIRECCIONES = 3
PLAZO_TOTAL_DESCARGA_S = 30.0


class DescargaFallida(Exception):
    """La URL no dio un PDF directo; el mensaje se puede enseñar tal cual al conductor."""


# ---------------------------------------------------------------- descarga


def _direcciones(host: str) -> list[str]:
    """IP a las que resuelve ``host`` (aparte para poder sustituirla en los tests)."""
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]


URL_NO_VALIDA = "La URL del DeCA no es válida."


def comprobar_url(url: str) -> list[str]:
    """Solo ``https://`` (Resolución 3º.1) y hosts públicos: la URL viene de un QR ajeno y el servidor no
    debe poder usarse para leer servicios internos (127.0.0.1, una VPN, metadatos…). Devuelve las IP
    validadas: la descarga se conecta a ellas (``_BackendFijado``), no a lo que resuelva el DNS después."""
    try:
        partes = urlsplit(url.strip())
        partes.port  # noqa: B018 — un puerto no numérico solo falla al leerlo
        httpx.URL(url.strip()).host  # noqa: B018 — httpx es más estricto (caracteres de control, IDNA)
    except (ValueError, httpx.InvalidURL):
        raise DescargaFallida(URL_NO_VALIDA) from None
    if partes.scheme != "https" or not partes.hostname:
        raise DescargaFallida("La URL del DeCA no es https:// (la Resolución exige HTTPS).")
    try:
        ips = _direcciones(partes.hostname)
    except (socket.gaierror, UnicodeError):
        raise DescargaFallida("No se encuentra el servidor de esa URL.") from None
    if not ips or not all(_ip_publica(ip) for ip in ips):
        raise DescargaFallida("Esa URL apunta a una red privada: no se descarga.")
    return ips


# IPv6 que llevan una IPv4 dentro y que ``is_global`` da por públicas (NAT64, IPv4-compatible obsoleta)
_REDES_V6_CON_V4 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"),
                    ipaddress.ip_network("::/96"))


def _ip_publica(texto: str) -> bool:
    ip = ipaddress.ip_address(texto.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip.ipv4_mapped or ip.sixtofour or ip.teredo or any(ip in red for red in _REDES_V6_CON_V4)
    ):
        return False
    return ip.is_global


def _clave_host(url: str) -> str:
    """El host tal como se lo pasa httpcore al conectar (IDNA, minúsculas, IPv6 sin corchetes)."""
    return httpx.URL(url).raw_host.decode("ascii").lower()


class _StreamConPlazo(httpcore.NetworkStream):
    """Socket que respeta un plazo total: cada lectura y escritura espera como mucho lo que queda y, vencido,
    corta. El timeout de httpx es por operación: sin esto, un servidor que gotea las cabeceras byte a byte
    alarga la descarga sin límite (el plazo del cuerpo ni siquiera ha empezado a contar)."""

    def __init__(self, stream: httpcore.NetworkStream, limite: float) -> None:
        self._stream = stream
        self._limite = limite

    def _queda(self, timeout: float | None) -> float:
        queda = self._limite - monotonic()
        if queda <= 0:
            raise httpcore.ReadTimeout("Plazo total de la descarga agotado")
        return queda if timeout is None else min(timeout, queda)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._stream.read(max_bytes, self._queda(timeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._stream.write(buffer, self._queda(timeout))

    def close(self) -> None:
        self._stream.close()

    def start_tls(self, ssl_context: Any, server_hostname: str | None = None,
                  timeout: float | None = None) -> httpcore.NetworkStream:
        return _StreamConPlazo(self._stream.start_tls(ssl_context, server_hostname, self._queda(timeout)),
                               self._limite)

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _BackendFijado(httpcore.SyncBackend):
    """Conecta a las IP que validó ``comprobar_url`` y nunca vuelve a resolver el nombre: sin esto, un DNS con
    TTL 0 podría dar una IP pública al comprobar y 127.0.0.1 al conectar (DNS rebinding). El TLS sigue
    usando el nombre de la URL (SNI y verificación del certificado), que httpcore toma de la petición."""

    def __init__(self) -> None:
        super().__init__()
        self._ips: dict[str, list[str]] = {}
        self.limite: float | None = None  # monotonic() en que vence la descarga entera (cabeceras incluidas)

    def fijar(self, host: str, ips: list[str]) -> None:
        self._ips[host.lower()] = list(ips)

    def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                    socket_options: Any = None) -> httpcore.NetworkStream:
        ips = self._ips.get(host.lower())
        if not ips:
            raise httpcore.ConnectError(f"{host} no tiene IP validada")
        error: Exception | None = None
        for ip in ips:  # varias IP validadas: si una no tiene ruta (IPv6 en Docker…), la siguiente
            if self.limite is not None:  # el plazo total cuenta también los intentos de conexión
                queda = self.limite - monotonic()
                if queda <= 0:
                    raise httpcore.ConnectTimeout(f"{host}: plazo total agotado al conectar")
                timeout = queda if timeout is None else min(timeout, queda)
            try:
                stream = super().connect_tcp(ip, port, timeout, local_address, socket_options)
                return stream if self.limite is None else _StreamConPlazo(stream, self.limite)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                error = e
        raise error or httpcore.ConnectError(host)


def _cliente() -> tuple[httpx.Client, _BackendFijado]:
    """Cliente httpx cuyo pool conecta por ``_BackendFijado`` (verificación TLS por defecto, sin proxy)."""
    backend = _BackendFijado()
    transporte = httpx.HTTPTransport(trust_env=False)
    # httpx no expone el backend de red: se sustituye el pool por uno igual con el backend propio
    transporte._pool = httpcore.ConnectionPool(ssl_context=httpx.create_ssl_context(trust_env=False),
                                               network_backend=backend)
    return httpx.Client(transport=transporte, headers={"User-Agent": "DeCA/1.0"}, trust_env=False), backend


@dataclass
class Descarga:
    pdf: bytes
    redirecciones: list[str] = field(default_factory=list)


def descargar_pdf(url: str, settings: Settings) -> Descarga:
    """GET sin cookies ni sesión, como mucho 3 redirecciones (cada destino comprobado) y 6 MB.

    Lanza ``DescargaFallida`` si no devuelve un PDF directamente: una página HTML, un login o un botón
    intermedio incumplen la Resolución 3º.3-4.
    """
    timeout = settings.importacion_timeout_s
    # El timeout de httpx es por lectura: un servidor que gotea un byte cada pocos segundos lo burla. El plazo
    # total lo aplica el socket (cabeceras incluidas) y, de respaldo, el bucle del cuerpo
    limite = monotonic() + PLAZO_TOTAL_DESCARGA_S
    redirecciones: list[str] = []
    http, backend = _cliente()
    backend.limite = limite
    with http:
        actual = url.strip()
        for _ in range(MAX_REDIRECCIONES + 1):
            ips = comprobar_url(actual)  # cada salto, validado (antes de que httpx lo analice) y fijado
            backend.fijar(_clave_host(actual), ips)
            try:
                with http.stream("GET", actual, follow_redirects=False, timeout=timeout) as r:
                    if r.is_redirect and "location" in r.headers:
                        try:
                            actual = urljoin(actual, r.headers["location"])
                        except ValueError:
                            raise DescargaFallida(URL_NO_VALIDA) from None
                        redirecciones.append(actual)
                        continue
                    if r.status_code != 200:
                        raise DescargaFallida(f"El servidor del DeCA respondió HTTP {r.status_code}.")
                    datos = bytearray()
                    for trozo in r.iter_bytes():
                        datos += trozo
                        if len(datos) > MAX_BYTES_PDF:
                            raise DescargaFallida("El documento pesa más de 6 MB: no parece un DeCA.")
                        if monotonic() > limite:
                            raise DescargaFallida("El servidor del DeCA no responde (tiempo agotado).")
            except httpx.TimeoutException:
                raise DescargaFallida("El servidor del DeCA no responde (tiempo agotado).") from None
            except httpx.HTTPError as exc:
                log.warning("Descarga de DeCA de tercero fallida (%s)", type(exc).__name__)
                raise DescargaFallida("No se pudo conectar con el servidor del DeCA.") from None
            if not datos.startswith(b"%PDF"):
                raise DescargaFallida("La URL no descarga el PDF directamente (da una página web o pide "
                                      "login): ese DeCA no cumple la Resolución.")
            return Descarga(pdf=bytes(datos), redirecciones=redirecciones)
        raise DescargaFallida("La URL hace demasiadas redirecciones.")


# ---------------------------------------------------------------- importar


@dataclass
class ResultadoImportacion:
    tercero: DecaTercero
    nuevo: bool  # False = ya estaba importado (misma URL, o mismo PDF sin URL)
    cambiado: bool = False  # ya importado, pero la URL sirve hoy otro PDF: la copia guardada está desfasada


def obtener(conn: sqlite3.Connection, tercero_id: int) -> DecaTercero:
    fila = conn.execute("SELECT * FROM decas_terceros WHERE id = ?", (tercero_id,)).fetchone()
    if fila is None:
        raise NoEncontrado(f"DeCA de tercero {tercero_id} no existe")
    return DecaTercero.from_row(fila)


def _existente(conn: sqlite3.Connection, url_origen: str | None, sha: str | None) -> DecaTercero | None:
    if url_origen:
        fila = conn.execute("SELECT id FROM decas_terceros WHERE url_origen = ?", (url_origen,)).fetchone()
    else:
        fila = conn.execute("SELECT id FROM decas_terceros WHERE sha256 = ? AND url_origen IS NULL",
                            (sha,)).fetchone()
    return obtener(conn, fila["id"]) if fila else None


def _matricula_habitual(conn: sqlite3.Connection, usuario: Usuario) -> str | None:
    if usuario.rol != "conductor" or usuario.vehiculo_habitual_id is None:
        return None
    return normalizar_matricula(fichas.obtener_vehiculo(conn, usuario.vehiculo_habitual_id).matricula)


# Matrícula española actual de tractora (4 cifras + 3 consonantes); la del remolque lleva una letra delante
_TRACTORA = re.compile(r"(?<![A-Z0-9])(\d{4})[ -]?([BCDFGHJKLMNPRSTVWXYZ]{3})(?![A-Z0-9])")


def _tractora_del_texto(texto: str, lectura: LecturaTercero) -> str | None:
    """El modelo a veces deja la tractora a null aunque está en el PDF (columnas mezcladas, un DeCA real).
    Respaldo determinista: solo si el texto tiene UNA matrícula de tractora distinta; con 0 o varias no se adivina."""
    candidatas = {a + b for a, b in _TRACTORA.findall(texto.upper())}
    candidatas.discard(normalizar_matricula(lectura.matricula_semirremolque))
    return candidatas.pop() if len(candidatas) == 1 else None


_FORMA_JURIDICA = {"S", "L", "A", "SL", "SA", "SLU", "SAU", "SLL", "SC", "SCOOP", "COOP"}


def _es_nuestro_nombre(leido: str | None, razon_social: str) -> bool:
    """Todas las palabras de nuestra razón social (sin la forma jurídica) están en el nombre leído."""
    nuestras = set(normalizar_nombre(razon_social).split()) - _FORMA_JURIDICA
    return bool(nuestras) and nuestras <= set(normalizar_nombre(leido or "").split())


def _nif_propio_del_texto(texto: str, lectura: LecturaTercero, settings: Settings) -> str | None:
    """Algún cargador pega nuestro NIF al rótulo vecino en el texto del PDF («DESTINATARIOB00000000») y el modelo
    lo deja a null. Respaldo determinista: solo nuestro NIF, solo si el nombre leído del transportista es el
    nuestro y el NIF está en el texto; cualquier otro NIF no se adivina (un PDF donde somos solo destinatario
    no pasa)."""
    if not settings.empresa_completa or not _es_nuestro_nombre(lectura.transportista_nombre,
                                                               settings.empresa_razon_social):
        return None
    return settings.empresa_nif if normalizar_nif(settings.empresa_nif) in normalizar_nif(texto) else None


def _campos_leidos(lectura: LecturaTercero, comprobaciones: list[Comprobacion], estado: str,
                   fecha: str | None) -> dict[str, Any]:
    """Columnas de ``decas_terceros`` que salen de la lectura: las mismas al importar y al releer."""
    return {
        "cargador": lectura.cargador_nombre, "cargador_nif": lectura.cargador_nif,
        "cargador_domicilio": lectura.cargador_domicilio, "transportista": lectura.transportista_nombre,
        "transportista_nif": lectura.transportista_nif,
        "envios_json": json.dumps(lectura.envios, ensure_ascii=False),
        "autorizacion_especial": lectura.autorizacion_especial, "fecha_transporte": fecha,
        "matricula_tractora": normalizar_matricula(lectura.matricula_tractora) or None,
        "matricula_semirremolque": normalizar_matricula(lectura.matricula_semirremolque) or None,
        "observaciones": lectura.observaciones, "modelo": lectura.modelo, "validacion_estado": estado,
        "validacion_detalle": json.dumps([c.model_dump() for c in comprobaciones], ensure_ascii=False),
    }


def _leer_y_validar(
    conn: sqlite3.Connection, settings: Settings, pdf: bytes, *, usuario: Usuario, hoy: date,
    duplicado_de: int | None, redirecciones: list[str] | None,
) -> tuple[LecturaTercero, list[Comprobacion], str, str | None]:
    """Texto del PDF → modelo (solo texto) → comprobaciones deterministas. Devuelve la lectura, las
    comprobaciones, el peor estado y la fecha del transporte normalizada (AAAA-MM-DD o None)."""
    texto = texto_y_metadatos(pdf)
    lectura = leer_deca_tercero(texto.texto, settings) if texto.texto else LecturaTercero()
    if texto.texto and not lectura.error:  # respaldos deterministas de lo que el modelo deja a null
        lectura.matricula_tractora = lectura.matricula_tractora or _tractora_del_texto(texto.texto, lectura)
        lectura.transportista_nif = lectura.transportista_nif or _nif_propio_del_texto(texto.texto, lectura, settings)
    comprobaciones = validacion_terceros.validar(
        lectura, texto, tamano=len(pdf),
        nif_empresa=settings.empresa_nif if settings.empresa_completa else None,
        matriculas_flota={normalizar_matricula(v.matricula) for v in fichas.listar_vehiculos(conn)},
        matricula_habitual=_matricula_habitual(conn, usuario), hoy=hoy,
        duplicado_de=duplicado_de, redirecciones=redirecciones,
    )
    leida = fecha_leida(lectura.fecha_transporte)
    return lectura, comprobaciones, validacion_terceros.peor(comprobaciones), leida.isoformat() if leida else None


def importar_pdf(
    conn: sqlite3.Connection,
    settings: Settings,
    usuario: Usuario,
    pdf: bytes,
    url_origen: str | None,
    *,
    redirecciones: list[str] | None = None,
) -> ResultadoImportacion:
    """Lee, valida y guarda el PDF; encola el aviso a conductor y oficina en la misma transacción.

    Quien lo importa siendo conductor queda como su conductor (el camión es el suyo).
    """
    sha = hashlib.sha256(pdf).hexdigest()
    previo = _existente(conn, url_origen, sha)
    if previo is not None:
        return ResultadoImportacion(tercero=previo, nuevo=False)
    otro = conn.execute("SELECT id FROM decas_terceros WHERE sha256 = ? ORDER BY id LIMIT 1", (sha,)).fetchone()
    lectura, comprobaciones, estado, fecha = _leer_y_validar(
        conn, settings, pdf, usuario=usuario, hoy=hoy_en(settings.zona_horaria),
        duplicado_de=otro["id"] if otro else None, redirecciones=redirecciones,
    )
    conductor_id = usuario.id if usuario.rol == "conductor" else None

    ahora = ahora_utc()
    relativa = f"terceros/{ahora:%Y/%m}/{sha}.pdf"
    ya_existia = (settings.data_dir / relativa).exists()  # mismo PDF con otra URL: fichero compartido
    destino = escribir_atomico(settings.data_dir / relativa, pdf, publicacion.MODO_PRIVADO)
    try:
        with transaccion(conn):
            # Otra importación de lo mismo (doble toque, cron y bot a la vez) pudo guardarlo mientras se
            # leía: dentro de BEGIN IMMEDIATE la comprobación ya no tiene carrera. El fichero es el mismo
            # (la ruta sale del sha), así que no se borra.
            previo = _existente(conn, url_origen, sha)
            if previo is not None:
                ya_existia = True
                return ResultadoImportacion(tercero=previo, nuevo=False)
            fila = {"url_origen": url_origen, "sha256": sha, "ruta_pdf": relativa, "tamano_pdf": len(pdf),
                    "redirecciones_json": json.dumps(redirecciones or []),
                    **_campos_leidos(lectura, comprobaciones, estado, fecha),
                    "conductor_id": conductor_id, "guardado_por": usuario.id, "guardado_en": iso_utc(ahora)}
            cur = conn.execute(
                f"INSERT INTO decas_terceros ({', '.join(fila)}) VALUES ({', '.join('?' * len(fila))})",
                tuple(fila.values()),
            )
            tercero_id = int(cur.lastrowid or 0)
            tercero = obtener(conn, tercero_id)
            auditoria.registrar(conn, deca_id=None, accion="importar_tercero", usuario=usuario, antes=None,
                                despues={"tercero_id": tercero_id,
                                         "registro": tercero.model_dump(mode="json")})
            notificaciones.encolar(
                conn, settings, "validacion_error" if estado == "error" else "importado",
                notificaciones.destinatarios(conn, settings, conductor_id), tercero_id=tercero_id,
            )
    except BaseException:
        if not ya_existia:
            destino.unlink(missing_ok=True)
        raise
    log.info("DeCA de tercero %s importado por %s (%s, %d bytes)", tercero_id, usuario.usuario, estado, len(pdf))
    return ResultadoImportacion(tercero=tercero, nuevo=True)


def releer(conn: sqlite3.Connection, settings: Settings, tercero_id: int, usuario: Usuario) -> DecaTercero:
    """Vuelve a leer un DeCA de tercero desde la copia guardada (p. ej. tras un fallo del modelo, 2026-10-22).
    Solo cambia lo leído y su validación; el PDF, su hash, la URL y la fecha de recepción no se tocan. La
    validación se hace como el día en que se recibió y con quien lo guardó. Sin avisos: oficina lo lanza."""
    antes = obtener(conn, tercero_id)
    if antes.ruta_pdf is None:
        raise ValueError(f"DeCA de tercero {tercero_id} purgado: no hay PDF que leer")
    pdf = (settings.data_dir / antes.ruta_pdf).read_bytes()
    if hashlib.sha256(pdf).hexdigest() != antes.sha256:
        raise ValueError(f"La copia del DeCA de tercero {tercero_id} no coincide con su SHA-256")
    otro = conn.execute("SELECT id FROM decas_terceros WHERE sha256 = ? AND id <> ? ORDER BY id LIMIT 1",
                        (antes.sha256, tercero_id)).fetchone()
    lectura, comprobaciones, estado, fecha = _leer_y_validar(
        conn, settings, pdf, usuario=fichas.obtener_usuario(conn, antes.guardado_por),
        hoy=a_madrid(antes.guardado_en, settings.zona_horaria).date(), duplicado_de=otro["id"] if otro else None,
        redirecciones=json.loads(antes.redirecciones_json or "[]"),
    )
    with transaccion(conn):
        campos = _campos_leidos(lectura, comprobaciones, estado, fecha)
        conn.execute(f"UPDATE decas_terceros SET {', '.join(f'{c} = ?' for c in campos)} WHERE id = ?",
                     (*campos.values(), tercero_id))
        despues = obtener(conn, tercero_id)
        auditoria.registrar(conn, deca_id=None, accion="releer_tercero", usuario=usuario,
                            antes={"tercero_id": tercero_id, "registro": antes.model_dump(mode="json")},
                            despues={"tercero_id": tercero_id, "registro": despues.model_dump(mode="json")})
    log.info("DeCA de tercero %s releído por %s (%s)", tercero_id, usuario.usuario, estado)
    return despues


def importar_desde_url(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, url: str, *, avisar_fallo: bool = True,
) -> ResultadoImportacion:
    """Flujo común del escáner, la foto del QR, el enlace pegado y el bot.

    URL ya importada → se vuelve a descargar solo para ver si el emisor la ha corregido (``_avisar_si_cambio``)
    y se devuelve el existente; la versión nueva no se importa (``url_origen`` es única). Si la descarga falla se
    avisa a oficina (urgente, salvo ``avisar_fallo=False``: la foto al bot quizá era un albarán con su propio QR) y
    se relanza
    ``DescargaFallida``: no hay nada que guardar.
    """
    url = url.strip()
    previo = _existente(conn, url, None)
    if previo is not None:
        return ResultadoImportacion(tercero=previo, nuevo=False,
                                    cambiado=_avisar_si_cambio(conn, settings, usuario, previo))
    try:
        descarga = descargar_pdf(url, settings)
    except DescargaFallida as e:
        log.warning("DeCA de tercero sin importar (usuario %s): %s", usuario.usuario, e)
        if avisar_fallo:
            _avisar_descarga_fallida(conn, settings, usuario, url, str(e))
        raise
    return importar_pdf(conn, settings, usuario, descarga.pdf, url, redirecciones=descarga.redirecciones)


def _avisar_descarga_fallida(conn: sqlite3.Connection, settings: Settings, usuario: Usuario, url: str,
                             motivo: str) -> None:
    """Auditoría y aviso urgente a oficina: el conductor tiene un DeCA que no se puede descargar."""
    auditoria.registrar(conn, deca_id=None, accion="importar_tercero_fallido", usuario=usuario, antes=None,
                        despues={"url": url, "motivo": motivo})
    conductor_id = usuario.id if usuario.rol == "conductor" else None
    notificaciones.encolar(conn, settings, "validacion_error",
                           notificaciones.destinatarios(conn, settings, conductor_id),
                           datos={"url": url, "motivo": motivo, "usuario": usuario.nombre})


@dataclass
class QrDeFoto:
    """Triaje de los QR de una foto: el DeCA del cargador si alguno lo daba."""

    tercero: ResultadoImportacion | None = None
    motivo_sin_deca: str | None = None  # había QR con URL pero ninguna descargó un PDF (el último motivo)
    es_imagen: bool = True  # False: el fichero no es una foto (y no se buscó ningún QR)


def importar_desde_foto(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, datos: bytes, *, avisar_fallo: bool = False,
) -> QrDeFoto:
    """Triaje común de la web, el bot y el escáner de respaldo: un albarán puede llevar varios QR (p. ej.
    el del albarán y el del DeCA) y se prueba cada URL hasta que una descargue un PDF. Si ninguna lo hace y
    ``avisar_fallo``, se avisa a oficina una sola vez (por la última); sin ``avisar_fallo`` no se avisa,
    porque la foto puede ser un albarán normal con su propio QR."""
    res = QrDeFoto()
    if not qr_lector.es_imagen(datos):
        res.es_imagen = False
        return res
    ultima: str | None = None
    for url in qr_lector.urls_en_foto(datos):
        try:
            res.tercero = importar_desde_url(conn, settings, usuario, url, avisar_fallo=False)
            return res
        except DescargaFallida as e:
            log.info("QR en foto de %s sin DeCA (%s)", usuario.usuario, e)
            res.motivo_sin_deca, ultima = str(e), url
    if avisar_fallo and ultima is not None and res.motivo_sin_deca is not None:
        _avisar_descarga_fallida(conn, settings, usuario, ultima, res.motivo_sin_deca)
    return res


def _avisar_si_cambio(
    conn: sqlite3.Connection, settings: Settings, usuario: Usuario, previo: DecaTercero,
) -> bool:
    """¿Sirve hoy la URL otro PDF que el guardado? Avisa (urgente) a conductor y oficina una sola vez por
    versión nueva. Sin red o con fallo de descarga se da por no cambiado: la copia guardada sigue valiendo."""
    try:
        descarga = descargar_pdf(previo.url_origen or "", settings)
    except DescargaFallida as e:
        log.info("Sin comprobar si cambió el DeCA de tercero %s: %s", previo.id, e)
        return False
    sha = hashlib.sha256(descarga.pdf).hexdigest()
    if sha == previo.sha256:
        return False
    ya_avisado = conn.execute(
        "SELECT 1 FROM auditoria WHERE accion = 'tercero_cambiado'"
        " AND json_extract(despues_json, '$.tercero_id') = ? AND json_extract(despues_json, '$.sha_nuevo') = ?",
        (previo.id, sha),
    ).fetchone()
    if not ya_avisado:
        with transaccion(conn):
            auditoria.registrar(conn, deca_id=None, accion="tercero_cambiado", usuario=usuario, antes=None,
                                despues={"tercero_id": previo.id, "url": previo.url_origen,
                                         "sha_guardado": previo.sha256, "sha_nuevo": sha})
            notificaciones.encolar(
                conn, settings, "validacion_error", notificaciones.destinatarios(conn, settings, previo.conductor_id),
                datos={"url": previo.url_origen, "usuario": usuario.nombre,
                       "motivo": f"El PDF de esta URL ha cambiado desde que se guardó (DeCA de tercero #{previo.id}): "
                                 "la copia guardada está desfasada. Pedid al consignatario el DeCA corregido."},
            )
        log.warning("El DeCA de tercero %s ha cambiado en origen", previo.id)
    return True


def asignar_conductor(
    conn: sqlite3.Connection, settings: Settings, tercero_id: int, conductor_id: int | None, usuario: Usuario
) -> DecaTercero:
    """Oficina asigna (o quita) el conductor; el nuevo conductor recibe el aviso."""
    antes = obtener(conn, tercero_id)
    with transaccion(conn):
        conn.execute("UPDATE decas_terceros SET conductor_id = ? WHERE id = ?", (conductor_id, tercero_id))
        auditoria.registrar(conn, deca_id=None, accion="asignar_conductor_tercero", usuario=usuario,
                            antes={"tercero_id": tercero_id, "conductor_id": antes.conductor_id},
                            despues={"tercero_id": tercero_id, "conductor_id": conductor_id})
        if conductor_id is not None and conductor_id != antes.conductor_id:
            conductor = fichas.obtener_usuario(conn, conductor_id)
            if conductor.activo and conductor.telegram_chat_id:
                notificaciones.encolar(conn, settings, "asignado", [(conductor.id, conductor.telegram_chat_id)],
                                       tercero_id=tercero_id)
    return obtener(conn, tercero_id)


# ---------------------------------------------------------------- listados


def listar(conn: sqlite3.Connection, *, conductor_id: int | None = None, limite: int = 100) -> list[DecaTercero]:
    sql, params = "SELECT * FROM decas_terceros", []
    if conductor_id is not None:
        sql += " WHERE conductor_id = ? OR guardado_por = ?"
        params += [conductor_id, conductor_id]
    filas = conn.execute(sql + " ORDER BY guardado_en DESC, id DESC LIMIT ?", (*params, limite)).fetchall()
    return [DecaTercero.from_row(f) for f in filas]


def de_hoy(conn: sqlite3.Connection, settings: Settings, usuario: Usuario | None) -> list[DecaTercero]:
    """Los de transporte hoy o importados hoy (hora de Madrid). Conductor: solo los suyos;
    ``None`` u oficina: todos."""
    hoy = hoy_en(settings.zona_horaria)
    inicio = iso_utc(datetime.combine(hoy, time.min, tzinfo=ZoneInfo(settings.zona_horaria)))
    sql = "SELECT * FROM decas_terceros WHERE (fecha_transporte = ? OR guardado_en >= ?)"
    params: list[Any] = [hoy.isoformat(), inicio]
    if usuario is not None and usuario.rol == "conductor":
        sql += " AND conductor_id = ?"
        params.append(usuario.id)
    filas = conn.execute(sql + " ORDER BY guardado_en DESC, id DESC", params).fetchall()
    return [DecaTercero.from_row(f) for f in filas]


def puede_ver(usuario: Usuario, tercero: DecaTercero) -> bool:
    return usuario.rol == "oficina" or usuario.id in (tercero.conductor_id, tercero.guardado_por)

"""Modelos pydantic del dominio DeCA.

Los modelos de lectura (``Cargador``, ``Vehiculo``, ``Usuario``, ``Envio``, ``Deca``) se construyen
desde una fila de SQLite con ``from_row``. Los formularios (``DecaForm``, ``EnvioForm``) normalizan
la entrada; la validación legal del art. 6 no está aquí sino en ``services.decas.validar_art6``,
porque un borrador puede estar incompleto.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, field_validator

Rol = Literal["oficina", "conductor"]
TipoVehiculo = Literal["tractora", "semirremolque", "rigido"]
EstadoDeca = Literal["borrador", "generado", "en_ruta", "entregado", "sustituido", "anulado"]

# Tope legal del PDF de un DeCA (Resolución 2º.1): el nuestro no lo pasa y uno mayor no puede ser un DeCA
TAMANO_MAX_PDF = 5 * 1024 * 1024

_SEPARADORES = re.compile(r"[\s\-.]+")
# Punto de miles (convención española, la misma que ``openrouter.normalizar_peso``): «24.500» son 24500
_MILES_PUNTO = re.compile(r"^\d{1,3}(\.\d{3})+$")


def normalizar_matricula(valor: str | None) -> str:
    """Mayúsculas, sin espacios, guiones ni puntos (``1234-abc`` → ``1234ABC``)."""
    return _SEPARADORES.sub("", valor or "").upper()


# Mismo criterio que la matrícula: mayúsculas y sin separadores
normalizar_nif = normalizar_matricula

_LETRAS_DNI = "TRWAGMYFPDXBNJZSQVHLCKE"
_FORMA_NIF = re.compile(r"\d{8}[A-Z]|[XYZ]\d{7}[A-Z]|[ABCDEFGHJNPQRSUVW]\d{7}[0-9A-J]")


def tiene_forma_de_nif_espanol(v: str) -> bool:
    """DNI, NIE o CIF por su forma (ya normalizado): lo demás, p. ej. un IVA extranjero, no se comprueba."""
    return _FORMA_NIF.fullmatch(v) is not None


def nif_espanol_valido(v: str) -> bool:
    """NIF (DNI), NIE o CIF ya normalizado con su letra o dígito de control correctos."""
    if re.fullmatch(r"\d{8}[A-Z]", v):
        return v[8] == _LETRAS_DNI[int(v[:8]) % 23]
    if re.fullmatch(r"[XYZ]\d{7}[A-Z]", v):
        return v[8] == _LETRAS_DNI[int(str("XYZ".index(v[0])) + v[1:8]) % 23]
    if re.fullmatch(r"[ABCDEFGHJNPQRSUVW]\d{7}[0-9A-J]", v):
        digitos = [int(c) for c in v[1:8]]
        pares = sum(digitos[1::2])
        impares = sum(sum(divmod(d * 2, 10)) for d in digitos[0::2])
        control = (10 - (pares + impares) % 10) % 10
        letra = "JABCDEFGHI"[control]
        if v[0] in "PQRSNW":
            return v[8] == letra
        if v[0] in "ABEH":
            return v[8] == str(control)
        return v[8] in {letra, str(control)}
    return False

_NO_ALFANUM = re.compile(r"[^A-Z0-9 ]+")


def peso_de_formulario(texto: str) -> str:
    """Peso escrito en un formulario como número con punto decimal: «24.500,5» → «24500.5», «24.500» → «24500»
    (punto de miles solo en grupos de tres cifras), «24500.5» igual. No valida que sea un número."""
    t = texto.strip()
    if "," in t:
        return t.replace(".", "").replace(",", ".")
    if _MILES_PUNTO.match(t):
        return t.replace(".", "")
    return t


def normalizar_nombre(texto: str) -> str:
    """Razón social para comparar: sin acentos, mayúsculas, solo letras y cifras separadas por un espacio."""
    sin_acentos = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return " ".join(_NO_ALFANUM.sub(" ", sin_acentos.upper()).split())


class _DesdeFila(BaseModel):
    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Self:
        return cls.model_validate({k: row[k] for k in row.keys() if k in cls.model_fields})


class Cargador(_DesdeFila):
    id: int
    razon_social: str
    nif: str
    domicilio: str
    email: str | None = None
    activo: bool = True
    creado_en: datetime
    enlace_token: str | None = None  # v8: enlace privado a sus DeCA (art. 8)


class Vehiculo(_DesdeFila):
    id: int
    matricula: str
    tipo: TipoVehiculo
    autorizacion_especial: str | None = None
    activo: bool = True
    creado_en: datetime
    # Regla del vehículo (esquema v2): se precargan en el borrador y siempre se pueden cambiar
    cargador_defecto_id: int | None = None
    destino_defecto: str | None = None
    semirremolque_defecto: str | None = None  # v7
    carga_util_max_kg: float | None = None  # v11: kg; None = la general (PESO_MAX_CARGA_KG)


class Usuario(_DesdeFila):
    id: int
    nombre: str
    usuario: str
    pin_hash: str
    rol: Rol
    activo: bool = True
    vehiculo_habitual_id: int | None = None
    creado_en: datetime
    # Bot de Telegram (esquema v3)
    telegram_chat_id: str | None = None
    telegram_codigo: str | None = None
    # Sesiones revocables (esquema v6)
    sesion_version: int = 0


class Envio(_DesdeFila):
    id: int
    deca_id: int
    orden: int
    origen: str
    destino: str
    naturaleza: str
    peso_kg: float | None = None
    magnitud_alternativa: str | None = None
    foto_id: int | None = None
    numero_albaran: str | None = None
    hora_carga: str | None = None  # HH:MM; dato interno, no sale en el PDF


PREFIJO_BORRADOR = "BORRADOR-"  # número provisional de un borrador hasta que se genera


class Deca(_DesdeFila):
    id: int
    numero: str
    version: int
    uuid_url: str
    cargador_id: int
    transportista_razon_social: str
    transportista_nif: str
    transportista_domicilio: str | None = None
    # v12: copia del cargador al emitir (lo que dice el PDF); None en borradores y emitidos antes de v12
    cargador_razon_social: str | None = None
    cargador_nif: str | None = None
    cargador_domicilio: str | None = None
    fecha_transporte: date
    matricula_tractora: str
    matricula_semirremolque: str | None = None
    autorizacion_especial: str | None = None
    observaciones: str | None = None
    estado: EstadoDeca
    conductor_id: int | None = None
    creado_por: int
    creado_en: datetime
    modificado_en: datetime
    generado_en: datetime | None = None
    en_ruta_en: datetime | None = None
    finalizado_en: datetime | None = None
    url_activa: bool = False
    url_desactivada_en: datetime | None = None
    sustituye_a: int | None = None
    sustituido_por: int | None = None
    motivo_cambio: str | None = None
    ruta_pdf: str | None = None  # relativa a settings.data_dir, p. ej. "pdf/26-00001-v1.pdf"
    hash_pdf: str | None = None
    tamano_pdf: int | None = None

    @property
    def tiene_numero(self) -> bool:
        """Los borradores llevan un número provisional ``BORRADOR-…`` hasta que se generan."""
        return not self.numero.startswith(PREFIJO_BORRADOR)


class EnvioTercero(BaseModel):
    origen: str | None = None
    destino: str | None = None
    naturaleza: str | None = None
    peso_o_magnitud: str | None = None
    numero_albaran: str | None = None  # desde 2026-10-22; los importados antes no lo traen


class Comprobacion(BaseModel):
    """Una comprobación determinista sobre un DeCA de tercero (``services.validacion_terceros``)."""

    clave: str
    resultado: Literal["ok", "aviso", "error"]
    texto: str


class DecaTercero(_DesdeFila):
    """DeCA emitido por otro obligado (consignatario o cargador) del que se guarda copia.

    Los datos son lo que se leyó del texto de su PDF: no se editan a mano (el PDF del tercero no se
    toca); si hay errores, se pide la corrección al emisor y se importa su nueva versión. Solo
    ``terceros.releer`` los rehace, leyendo otra vez la misma copia.
    """

    id: int
    url_origen: str | None = None  # URL del QR del tercero; None si llegó solo el PDF sin QR legible
    sha256: str
    ruta_pdf: str | None = None  # relativa a settings.data_dir; None tras la purga
    tamano_pdf: int
    redirecciones_json: str | None = None
    cargador: str | None = None
    cargador_nif: str | None = None
    cargador_domicilio: str | None = None
    transportista: str | None = None
    transportista_nif: str | None = None
    envios_json: str | None = None
    autorizacion_especial: str | None = None
    fecha_transporte: date | None = None
    matricula_tractora: str | None = None
    matricula_semirremolque: str | None = None
    observaciones: str | None = None
    modelo: str | None = None
    validacion_estado: Literal["ok", "aviso", "error"]
    validacion_detalle: str
    conductor_id: int | None = None
    guardado_por: int
    guardado_en: datetime
    purgado_en: datetime | None = None

    # Los dos JSON los escribe solo ``terceros.importar_pdf`` con ``json.dumps``: siempre listas de objetos
    @property
    def envios(self) -> list[EnvioTercero]:
        return [EnvioTercero.model_validate(e) for e in json.loads(self.envios_json or "[]")]

    @property
    def comprobaciones(self) -> list[Comprobacion]:
        return [Comprobacion.model_validate(c) for c in json.loads(self.validacion_detalle or "[]")]

    @property
    def avisos(self) -> list[str]:
        """Textos de las comprobaciones que no salieron ``ok``, primero los errores."""
        malas = [c for c in self.comprobaciones if c.resultado != "ok"]
        return [c.texto for c in sorted(malas, key=lambda c: c.resultado != "error")]


def texto_o_none(valor: str | None) -> str | None:
    """Texto sin espacios en los extremos, o None si queda vacío."""
    if valor is None:
        return None
    valor = valor.strip()
    return valor or None


_HORA = re.compile(r"(?<!\d)([01]?\d|2[0-3])\s*[:.hH]\s*([0-5]\d)(?!\d)")


def normalizar_hora(valor: str | None) -> str | None:
    """«15:33», «15.33», «9:05» o «15:33:10» → «HH:MM»; None si no hay una hora válida."""
    if valor is None:
        return None
    m = _HORA.search(valor)
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


class EnvioForm(BaseModel):
    origen: str = ""
    destino: str = ""
    naturaleza: str = ""
    peso_kg: float | None = None
    magnitud_alternativa: str | None = None
    foto_id: int | None = None
    numero_albaran: str | None = None
    hora_carga: str | None = None

    @field_validator("hora_carga", mode="before")
    @classmethod
    def _hora(cls, v: str | None) -> str | None:
        return normalizar_hora(v)

    @field_validator("origen", "destino", "naturaleza", mode="before")
    @classmethod
    def _limpiar(cls, v: str | None) -> str:
        return (v or "").strip()

    @field_validator("magnitud_alternativa", "numero_albaran", mode="before")
    @classmethod
    def _limpiar_opcional(cls, v: str | None) -> str | None:
        return texto_o_none(v)

    @field_validator("peso_kg", mode="before")
    @classmethod
    def _peso(cls, v: object) -> object:
        # Acepta "24.500,5", "24.500" o "24500.5" desde formularios; vacío → None.
        if isinstance(v, str):
            return peso_de_formulario(v) or None
        return v


class DecaForm(BaseModel):
    cargador_id: int
    fecha_transporte: date
    matricula_tractora: str = ""
    matricula_semirremolque: str | None = None
    autorizacion_especial: str | None = None
    observaciones: str | None = None
    conductor_id: int | None = None
    envios: list[EnvioForm] = []

    @field_validator("matricula_tractora", mode="before")
    @classmethod
    def _tractora(cls, v: str | None) -> str:
        return normalizar_matricula(v)

    @field_validator("matricula_semirremolque", mode="before")
    @classmethod
    def _semi(cls, v: str | None) -> str | None:
        return normalizar_matricula(v) or None

    @field_validator("autorizacion_especial", "observaciones", mode="before")
    @classmethod
    def _opcionales(cls, v: str | None) -> str | None:
        return texto_o_none(v)

"""Modelos del resultado de la extracción y el esquema JSON estricto que se pide al modelo.

Nunca hay campo NIF ni domicilio: el cargador se elige siempre de la ficha, no de la foto.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Confianza = Literal["alta", "media", "baja"]
CONFIANZAS: tuple[str, ...] = ("alta", "media", "baja")
FALTA_CLAVE = "Falta OPENROUTER_API_KEY"

# Campos del albarán que se piden al modelo, en el orden en que se muestran. Cada foto es un albarán y
# da una línea de envío (un movimiento); cargador y fecha son del DeCA y se fusionan entre fotos.
CAMPOS: tuple[str, ...] = ("origen", "destino", "naturaleza", "peso_kg", "numero_albaran", "hora_carga",
                           "cargador_texto", "fecha")


class CampoExtraido(BaseModel):
    """Un dato leído de la foto con la confianza que declara el modelo."""

    valor: str | None
    confianza: Confianza


def _campo_vacio() -> CampoExtraido:
    return CampoExtraido(valor=None, confianza="baja")


class ExtraccionResult(BaseModel):
    """Resultado de leer la foto de un albarán (o de fusionar varias, para cargador y fecha)."""

    origen: CampoExtraido
    destino: CampoExtraido
    naturaleza: CampoExtraido
    peso_kg: CampoExtraido
    numero_albaran: CampoExtraido = Field(default_factory=_campo_vacio)  # lecturas guardadas antes de la v9 no lo traen
    hora_carga: CampoExtraido = Field(default_factory=_campo_vacio)  # ídem antes de la v10; HH:MM
    cargador_texto: CampoExtraido
    fecha: CampoExtraido  # AAAA-MM-DD si aparece
    # Se ve algún QR en el documento, aunque no se lea (lecturas antiguas: False). CÓDIGO MUERTO DOCUMENTADO: se
    # pide, se guarda y se prueba, pero hoy no decide nada (el descarte usa ``tiene_qr_deca``). Se deja en el
    # esquema porque quitarlo cambia lo que se pide al modelo y eso solo se valida con fotos reales.
    tiene_qr: bool = False
    tiene_qr_deca: bool = False  # se ve el QR rotulado «DeCA» (suele ser pequeño), aunque no se lea
    notas: str | None = None
    modelo: str | None = None
    # Leída por ``Settings.openrouter_model_respaldo`` tras fallar el principal: todos los campos van en «baja»
    # y la revisión (formulario y bot) lo avisa. Queda en ``fotos.extraccion_json`` con ``modelo``
    respaldo: bool = False
    error: str | None = None

    @classmethod
    def vacio(cls, error: str | None = None, modelo: str | None = None) -> ExtraccionResult:
        """Resultado sin datos: todos los campos a null con confianza baja."""
        return cls(**{c: _campo_vacio() for c in CAMPOS}, error=error, modelo=modelo)


def _esquema_campo(descripcion: str) -> dict[str, Any]:
    return {
        "type": "object",
        "description": descripcion,
        "properties": {
            "valor": {"type": ["string", "null"]},
            "confianza": {"type": "string", "enum": list(CONFIANZAS)},
        },
        "required": ["valor", "confianza"],
        "additionalProperties": False,
    }


JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "origen": _esquema_campo("Lugar de carga de la mercancía"),
        "destino": _esquema_campo("Lugar de entrega de la mercancía"),
        "naturaleza": _esquema_campo("Nombre genérico de la mercancía transportada"),
        "peso_kg": _esquema_campo("Peso en kilogramos, solo cifras, sin unidades"),
        "numero_albaran": _esquema_campo("Número del albarán, ticket o documento de carga tal cual aparece"),
        "hora_carga": _esquema_campo("Hora de carga (entrada a la instalación) en formato HH:MM"),
        "cargador_texto": _esquema_campo("Nombre del cargador tal cual aparece, sin NIF"),
        "fecha": _esquema_campo("Fecha del transporte en formato AAAA-MM-DD"),
        "tiene_qr": {"type": "boolean",
                     "description": "true si en el documento se ve algún código QR, nítido o borroso"},
        "tiene_qr_deca": {"type": "boolean",
                          "description": "true solo si se ve un código QR rotulado «DeCA» (no cualquier otro QR)"},
        "notas": {"type": ["string", "null"], "description": "Observaciones breves sobre la lectura"},
    },
    "required": [*CAMPOS, "tiene_qr", "tiene_qr_deca", "notas"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------- DeCA de terceros

# Datos del art. 6 que se leen del TEXTO del PDF de un DeCA ajeno (nunca de una imagen). Lo que no
# aparece va a null: la validación es determinista y en Python (``services.validacion_terceros``).
CAMPOS_TERCERO: tuple[str, ...] = (
    "cargador_nombre", "cargador_nif", "cargador_domicilio", "transportista_nombre", "transportista_nif",
    "autorizacion_especial", "fecha_transporte", "matricula_tractora", "matricula_semirremolque",
    "observaciones",
)
CAMPOS_ENVIO_TERCERO: tuple[str, ...] = ("origen", "destino", "naturaleza", "peso_o_magnitud", "numero_albaran")


class LecturaTercero(BaseModel):
    """Lo leído del texto de un DeCA emitido por otro; todo puede faltar."""

    cargador_nombre: str | None = None
    cargador_nif: str | None = None
    cargador_domicilio: str | None = None
    transportista_nombre: str | None = None
    transportista_nif: str | None = None
    envios: list[dict[str, str | None]] = []
    autorizacion_especial: str | None = None
    fecha_transporte: str | None = None  # AAAA-MM-DD
    matricula_tractora: str | None = None
    matricula_semirremolque: str | None = None
    observaciones: str | None = None
    modelo: str | None = None
    error: str | None = None


_TEXTO_O_NULL: dict[str, Any] = {"type": ["string", "null"]}

JSON_SCHEMA_TERCERO: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{c: _TEXTO_O_NULL for c in CAMPOS_TERCERO},
        "envios": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {c: _TEXTO_O_NULL for c in CAMPOS_ENVIO_TERCERO},
                "required": list(CAMPOS_ENVIO_TERCERO),
                "additionalProperties": False,
            },
        },
    },
    "required": [*CAMPOS_TERCERO, "envios"],
    "additionalProperties": False,
}

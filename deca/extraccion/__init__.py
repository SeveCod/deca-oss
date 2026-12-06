"""Extracción de datos del albarán a partir de fotos (OpenRouter, visión, JSON estructurado)."""

from deca.extraccion.esquema import JSON_SCHEMA, CampoExtraido, ExtraccionResult, LecturaTercero
from deca.extraccion.fusion import fusionar
from deca.extraccion.imagen import preparar_imagen
from deca.extraccion.openrouter import extraer_campos, leer_deca_tercero, plazo_lectura

__all__ = [
    "JSON_SCHEMA",
    "CampoExtraido",
    "ExtraccionResult",
    "LecturaTercero",
    "extraer_campos",
    "fusionar",
    "leer_deca_tercero",
    "plazo_lectura",
    "preparar_imagen",
]

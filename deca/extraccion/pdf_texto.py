"""Texto seleccionable y metadatos de un PDF ajeno (DeCA de terceros) con pypdf."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

from pypdf import PdfReader

logger = logging.getLogger("deca.extraccion")


@dataclass
class TextoPdf:
    texto: str  # vacío si el PDF no tiene texto seleccionable (escaneado) o no se pudo leer
    creation_date: str | None
    legible: bool  # False si pypdf no pudo abrirlo


def texto_y_metadatos(pdf: bytes) -> TextoPdf:
    try:
        lector = PdfReader(io.BytesIO(pdf))
        texto = "\n".join((pagina.extract_text() or "") for pagina in lector.pages).strip()
        meta = lector.metadata
        creacion = meta.get("/CreationDate") if meta else None
    except Exception:  # pypdf lanza de todo ante PDF raros; el llamador lo trata como ilegible
        logger.warning("No se pudo leer el PDF del DeCA de tercero", exc_info=True)
        return TextoPdf(texto="", creation_date=None, legible=False)
    return TextoPdf(texto=texto, creation_date=str(creacion) if creacion else None, legible=True)

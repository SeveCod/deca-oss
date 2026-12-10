"""Texto seleccionable y metadatos de un PDF ajeno (DeCA de terceros) con pypdf."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from time import monotonic

from pypdf import PdfReader

logger = logging.getLogger("deca.extraccion")

# Un DeCA cabe en una o dos páginas. Sin tope, un PDF de pocos KB con cientos de páginas que comparten un contenido
# caro de extraer ocupa un núcleo minutos (se dispara con cualquier QR https en la foto de un albarán).
MAX_PAGINAS_TEXTO = 10
PLAZO_TEXTO_S = 5.0


@dataclass
class TextoPdf:
    texto: str  # vacío si el PDF no tiene texto seleccionable (escaneado) o no se pudo leer
    creation_date: str | None
    legible: bool  # False si pypdf no pudo abrirlo


def texto_y_metadatos(pdf: bytes) -> TextoPdf:
    try:
        lector = PdfReader(io.BytesIO(pdf))
        limite = monotonic() + PLAZO_TEXTO_S
        trozos: list[str] = []
        for i, pagina in enumerate(lector.pages):
            if i >= MAX_PAGINAS_TEXTO or monotonic() > limite:
                logger.warning("PDF de tercero leído solo hasta la página %d (tope de páginas o de tiempo)", i)
                break
            trozos.append(pagina.extract_text() or "")
        texto = "\n".join(trozos).strip()
        meta = lector.metadata
        creacion = meta.get("/CreationDate") if meta else None
    except Exception:  # pypdf lanza de todo ante PDF raros; el llamador lo trata como ilegible
        logger.warning("No se pudo leer el PDF del DeCA de tercero", exc_info=True)
        return TextoPdf(texto="", creation_date=None, legible=False)
    return TextoPdf(texto=texto, creation_date=str(creacion) if creacion else None, legible=True)

"""Lectura de códigos QR (zxing-cpp) en una foto o en las imágenes de un PDF: DeCA de terceros.

Solo interesan los QR que codifican una URL http(s): es lo que exige la Resolución 2º.3 para el DeCA.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from typing import Any

import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader

from deca.extraccion.imagen import FORMATOS_ADMITIDOS, MAX_PIXELES_FOTO

logger = logging.getLogger("deca.extraccion")

MAX_PAGINAS_PDF = 3  # el QR va en la cabecera: no hace falta recorrer un PDF entero
# Topes de memoria: unos KB comprimidos pueden ser cientos de MB al decodificar (auditoría 2026-10-02).
# Un QR legible no necesita más de 2000 px de lado; una foto de móvil no pasa de 40 Mpx.
LADO_QR = 2000  # primera pasada y teselas del segundo intento a resolución completa
MAX_PIXELES_QR = LADO_QR * LADO_QR


def es_url(texto: str) -> bool:
    return texto.lower().startswith(("https://", "http://")) and " " not in texto.strip()


def textos_en_imagen(imagen: Image.Image) -> list[str]:
    """Contenido de todos los QR descifrados en la imagen (URL o no), en el orden de zxing y sin repetir."""
    try:
        codigos = zxingcpp.read_barcodes(imagen.convert("RGB"),
                                         formats=zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.QRCode))
    except Exception:  # zxing-cpp no documenta sus excepciones; una imagen rara no puede tumbar el bot
        logger.warning("No se pudo analizar la imagen en busca de QR", exc_info=True)
        return []
    textos: list[str] = []
    for c in codigos:
        texto = c.text.strip()
        if texto and texto not in textos:
            textos.append(texto)
    return textos


def urls_en_imagen(imagen: Image.Image) -> list[str]:
    """URLs de los QR de la imagen, en el orden en que los encuentra zxing y sin repetir."""
    return [t for t in textos_en_imagen(imagen) if es_url(t)]


def _teselas(img: Image.Image) -> Iterator[Image.Image]:
    """Recortes de ``LADO_QR`` px como mucho, solapados la mitad: un QR pequeño cabe entero en alguno.
    Generador: cada recorte copia píxeles y solo vive uno a la vez."""
    paso = LADO_QR // 2
    xs = range(0, max(img.width - paso, 1), paso)
    ys = range(0, max(img.height - paso, 1), paso)
    for y in ys:
        for x in xs:
            yield img.crop((x, y, min(x + LADO_QR, img.width), min(y + LADO_QR, img.height)))


def textos_en_foto(datos: bytes) -> list[str]:
    """Contenido de los QR descifrados en una foto JPEG/PNG (girada según su EXIF); lista vacía si no es
    una imagen. Lista vacía con un QR a la vista = foto borrosa, lejana o movida.

    Primero a ≤ 2000 px; si ahí no sale ninguna URL y la foto es mayor, por teselas a resolución completa:
    el QR «DeCA» de algunos cargadores es pequeño y denso, y al reducir la foto a la mitad pierde los módulos
    (decisión del propietario 2026-10-26: intentar sacarlo de la foto antes de dar el albarán por papel)."""
    try:
        with Image.open(io.BytesIO(datos), formats=FORMATOS_ADMITIDOS) as img:  # perezoso: aún no ha decodificado nada
            if img.width * img.height > MAX_PIXELES_FOTO:
                logger.warning("Foto de %dx%d descartada para leer QR: demasiado grande", img.width, img.height)
                return []
            grande = img.width * img.height > MAX_PIXELES_QR
            if grande:
                img.draft("RGB", (LADO_QR, LADO_QR))  # JPEG: reduce ya al decodificar
                img.thumbnail((LADO_QR, LADO_QR))
            textos = textos_en_imagen(ImageOps.exif_transpose(img))
        if not grande or any(es_url(t) for t in textos):
            return textos
        # Solo aquí se decodifica la foto entera (hasta 40 Mpx): la primera pasada no la necesita
        with Image.open(io.BytesIO(datos), formats=FORMATOS_ADMITIDOS) as completa:
            original = ImageOps.exif_transpose(completa)
            for tesela in _teselas(original):
                for texto in textos_en_imagen(tesela):
                    if texto not in textos:
                        textos.append(texto)
            if any(es_url(t) for t in textos):
                logger.info("QR con URL leído solo a resolución completa (%dx%d)", original.width, original.height)
        return textos
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return []


def es_imagen(datos: bytes) -> bool:
    """¿Pillow reconoce los bytes como JPEG/PNG? Solo lee la cabecera."""
    try:
        with Image.open(io.BytesIO(datos), formats=FORMATOS_ADMITIDOS):
            return True
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return False


def urls_en_foto(datos: bytes) -> list[str]:
    """URLs de los QR de una foto; lista vacía si no es una imagen."""
    return [t for t in textos_en_foto(datos) if es_url(t)]


def _pixeles(pagina: Any, clave: str | list[str] | tuple[str, ...]) -> int:
    """Ancho × alto declarados por la imagen (``/Width``, ``/Height``) sin decodificarla. ``clave`` es la
    de ``pagina.images``: un nombre, o la ruta de nombres si la imagen va dentro de un formulario."""
    ruta = (clave,) if isinstance(clave, str) else tuple(clave)
    recursos = pagina["/Resources"]
    for nombre in ruta[:-1]:
        recursos = recursos["/XObject"][nombre].get_object()["/Resources"]
    xobjeto = recursos["/XObject"][ruta[-1]].get_object()
    return int(xobjeto["/Width"]) * int(xobjeto["/Height"])


def urls_en_pdf(pdf: bytes) -> list[str]:
    """URLs de los QR incrustados como imagen en las primeras páginas del PDF.

    Un QR dibujado como vectores no se detecta (haría falta rasterizar el PDF): entonces la copia se
    guarda sin URL de origen.
    """
    urls: list[str] = []
    try:
        lector = PdfReader(io.BytesIO(pdf))
        for pagina in lector.pages[:MAX_PAGINAS_PDF]:
            for clave in pagina.images.keys():
                if _pixeles(pagina, clave) > MAX_PIXELES_QR:  # antes de decodificarla
                    continue
                imagen = pagina.images[clave]
                if imagen.image is None:
                    continue
                for url in urls_en_imagen(imagen.image):
                    if url not in urls:
                        urls.append(url)
    except Exception:  # pypdf lanza de todo ante PDF raros; sin QR legible simplemente no hay URL
        logger.warning("No se pudieron leer las imágenes del PDF en busca de QR", exc_info=True)
    return urls

"""Preparación de la foto antes de enviarla al modelo: rotación EXIF, RGB, lado mayor acotado, JPEG q85."""

from __future__ import annotations

import io

from PIL import Image, ImageOps, UnidentifiedImageError

# Solo lo que sube un móvil; el resto de decodificadores de Pillow (TIFF, GIF, BMP, JPEG 2000…) no se alcanza
FORMATOS_ADMITIDOS = ["JPEG", "PNG"]
# Una foto de móvil no pasa de 40 Mpx. Es también el tope de lo que se decodifica: un PNG de pocos KB y
# 13000×13000 px ocuparía más de 1,5 GB. El JPEG se decodifica ya reducido (hasta 1/8 de lado), así que cuenta su
# tamaño a esa escala; el PNG no se puede reducir al decodificar y cuenta entero.
MAX_PIXELES_FOTO = 40_000_000

CALIDAD_JPEG = 85


def preparar_imagen(datos: bytes, lado_max: int = 2000) -> bytes:
    """Devuelve la imagen como JPEG RGB con la orientación EXIF aplicada y el lado mayor <= lado_max.

    Lanza ValueError si Pillow no reconoce los bytes como imagen (p. ej. HEIC sin soporte).
    """
    try:
        img: Image.Image = Image.open(io.BytesIO(datos), formats=FORMATOS_ADMITIDOS)
        reduccion = 64 if img.format == "JPEG" else 1
        if img.width * img.height > MAX_PIXELES_FOTO * reduccion:
            raise ValueError(f"La imagen mide {img.width}×{img.height} px: demasiado grande para una foto")
        if max(img.size) > lado_max:
            # JPEG: decodifica ya a 1/2, 1/4 o 1/8 sin bajar de lado_max (una foto de 12 Mpx no pasa por 36 MB de RGB)
            escala = lado_max / max(img.size)
            img.draft("RGB", (round(img.width * escala), round(img.height * escala)))
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError(
            "No se pudo abrir la imagen: formato no reconocido o fichero dañado (usa JPEG o PNG)"
        ) from exc

    img = ImageOps.exif_transpose(img)

    if img.mode in ("RGBA", "LA", "P"):
        # La transparencia se aplana sobre blanco para que el texto siga legible
        img = img.convert("RGBA")
        fondo = Image.new("RGB", img.size, (255, 255, 255))
        fondo.paste(img, mask=img.getchannel("A"))
        img = fondo
    elif img.mode != "RGB":
        img = img.convert("RGB")

    # thumbnail mantiene la proporción y nunca amplía
    img.thumbnail((lado_max, lado_max), Image.Resampling.LANCZOS)

    salida = io.BytesIO()
    img.save(salida, format="JPEG", quality=CALIDAD_JPEG, optimize=True)
    return salida.getvalue()

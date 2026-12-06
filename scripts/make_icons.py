"""Genera los iconos de la PWA (192 y 512 px): fondo azul oscuro y el texto "DeCA" en blanco, sin marcas.

Uso: uv run python scripts/make_icons.py
"""

from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger("deca.icons")

FONDO = (13, 42, 82)  # azul oscuro
TEXTO = (255, 255, 255)
DESTINO = Path(__file__).resolve().parent.parent / "deca" / "web" / "static"
TAMANOS = (192, 512)


def _fuente(tamano: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Fuente TrueType si hay alguna conocida; si no, la por defecto de Pillow escalable (>= 10.1)."""
    candidatas = (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )
    for ruta in candidatas:
        if Path(ruta).exists():
            return ImageFont.truetype(ruta, tamano)
    return ImageFont.load_default(size=tamano)


def crear_icono(lado: int) -> Image.Image:
    img = Image.new("RGB", (lado, lado), FONDO)
    draw = ImageDraw.Draw(img)
    fuente = _fuente(int(lado * 0.30))
    # Centrado real con anchor "mm" (centro horizontal y vertical del texto)
    draw.text((lado / 2, lado / 2), "DeCA", font=fuente, fill=TEXTO, anchor="mm")
    return img


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    DESTINO.mkdir(parents=True, exist_ok=True)
    for lado in TAMANOS:
        ruta = DESTINO / f"icon-{lado}.png"
        crear_icono(lado).save(ruta, format="PNG", optimize=True)
        logger.info("Icono escrito: %s", ruta)


if __name__ == "__main__":
    main()

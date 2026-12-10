"""Tests de preparar_imagen: redimensionado, conversión a JPEG y rotación EXIF."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from deca.extraccion.imagen import preparar_imagen


def _imagen_bytes(ancho: int, alto: int, formato: str, modo: str = "RGB", exif: Image.Exif | None = None) -> bytes:
    buf = io.BytesIO()
    img = Image.new(modo, (ancho, alto), color=(200, 30, 30) if modo == "RGB" else (200, 30, 30, 128))
    kwargs = {"exif": exif} if exif is not None else {}
    img.save(buf, format=formato, **kwargs)
    return buf.getvalue()


def _abrir(datos: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(datos))
    img.load()
    return img


def test_reduce_lado_mayor_a_2000_manteniendo_proporcion() -> None:
    salida = _abrir(preparar_imagen(_imagen_bytes(4000, 3000, "JPEG")))
    assert salida.format == "JPEG"
    assert salida.size == (2000, 1500)


def test_imagen_pequena_no_se_amplia() -> None:
    salida = _abrir(preparar_imagen(_imagen_bytes(800, 600, "JPEG")))
    assert salida.size == (800, 600)


def test_lado_max_configurable() -> None:
    salida = _abrir(preparar_imagen(_imagen_bytes(3000, 4000, "JPEG"), lado_max=1000))
    assert salida.size == (750, 1000)


def test_png_con_transparencia_sale_jpeg_rgb() -> None:
    salida = _abrir(preparar_imagen(_imagen_bytes(300, 200, "PNG", modo="RGBA")))
    assert salida.format == "JPEG"
    assert salida.mode == "RGB"
    assert salida.size == (300, 200)


def test_exif_orientacion_6_gira_la_imagen() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: girar 90º en sentido horario al mostrar
    salida = _abrir(preparar_imagen(_imagen_bytes(400, 200, "JPEG", exif=exif)))
    assert salida.size == (200, 400)
    # Tras aplicar la rotación, la orientación ya no debe quedar marcada
    assert salida.getexif().get(0x0112, 1) == 1


def test_bytes_que_no_son_imagen_dan_value_error() -> None:
    with pytest.raises(ValueError, match="imagen"):
        preparar_imagen(b"esto no es una imagen")


def test_bytes_vacios_dan_value_error() -> None:
    with pytest.raises(ValueError):
        preparar_imagen(b"")


def test_jpeg_grande_se_decodifica_reducido_sin_bajar_de_lado_max(monkeypatch: pytest.MonkeyPatch) -> None:
    tamanos: list[tuple[int, int]] = []
    original = Image.Image.load

    def espia(self: Image.Image, *a: object, **k: object) -> object:
        tamanos.append(self.size)
        return original(self, *a, **k)

    datos = _imagen_bytes(8000, 6000, "JPEG")
    monkeypatch.setattr(Image.Image, "load", espia)
    salida = _abrir(preparar_imagen(datos))
    assert max(salida.size) == 2000
    assert max(tamanos[0]) < 8000  # decodificó a escala reducida
    assert max(tamanos[0]) >= 2000  # nunca por debajo de lado_max


@pytest.mark.parametrize("formato", ["GIF", "TIFF", "BMP"])
def test_formatos_que_no_sube_un_movil_se_rechazan(formato: str) -> None:
    """Defensa en profundidad: solo se abren JPEG y PNG (los demás decodificadores de Pillow no se alcanzan)."""
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, format=formato)
    with pytest.raises(ValueError):
        preparar_imagen(buf.getvalue())


def test_qr_lector_ignora_formatos_no_admitidos() -> None:
    from deca.extraccion.qr_lector import textos_en_foto

    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, format="TIFF")
    assert textos_en_foto(buf.getvalue()) == []


def test_png_de_pocos_kb_y_demasiados_pixeles_no_se_decodifica() -> None:
    """Un PNG blanco de 7000×7000 px pesa unos KB y, decodificado en RGB, ~150 MB: se rechaza antes de cargarlo."""
    buf = io.BytesIO()
    Image.new("1", (7000, 7000), 1).save(buf, format="PNG")
    assert len(buf.getvalue()) < 100_000
    with pytest.raises(ValueError, match="demasiado grande"):
        preparar_imagen(buf.getvalue())

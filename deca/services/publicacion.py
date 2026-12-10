"""Ficheros de PDF en disco: copia pública (URL del QR) y archivo de conservación.

- ``data/public/<uuid>.pdf``: solo mientras la URL está activa; nginx la sirve directamente.
- ``data/pdf/<numero>-v<version>.pdf``: archivo durante ``MESES_RETENCION`` meses; nunca se sirve en público.
"""

from __future__ import annotations

from pathlib import Path

from deca.config import Settings, escribir_atomico

# Archivo y copias de terceros: datos personales, solo la app. La copia pública, 0644 para que nginx la lea.
MODO_PRIVADO = 0o640


def url_publica(settings: Settings, uuid_url: str) -> str:
    return f"{settings.base_url.rstrip('/')}/d/{uuid_url}.pdf"


def ruta_publica(settings: Settings, uuid_url: str) -> Path:
    return settings.public_dir / f"{uuid_url}.pdf"


def ruta_archivo(settings: Settings, numero: str, version: int) -> Path:
    return settings.pdf_dir / f"{numero}-v{version}.pdf"


def publicar(settings: Settings, uuid_url: str, pdf: bytes) -> Path:
    """Escribe la copia pública con permisos 0644 (legible por nginx)."""
    return escribir_atomico(ruta_publica(settings, uuid_url), pdf, 0o644)


def desactivar(settings: Settings, uuid_url: str) -> bool:
    """Borra SOLO la copia pública; devuelve si existía. El archivo no se toca."""
    ruta = ruta_publica(settings, uuid_url)
    existia = ruta.exists()
    ruta.unlink(missing_ok=True)
    return existia


def archivar(settings: Settings, numero: str, version: int, pdf: bytes) -> Path:
    return escribir_atomico(ruta_archivo(settings, numero, version), pdf, MODO_PRIVADO)

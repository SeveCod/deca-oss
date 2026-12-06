"""Utilidades de tiempo.

En la BD todo se guarda en UTC como ISO 8601 con sufijo ``Z`` (resolución de segundos, para que la
comparación de cadenas equivalga a la comparación de instantes). En pantalla y en el PDF se muestra
en la zona horaria de la configuración (por defecto Europe/Madrid).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

ZONA_POR_DEFECTO = "Europe/Madrid"


def ahora_utc() -> datetime:
    """Instante actual, aware en UTC y sin microsegundos."""
    return datetime.now(UTC).replace(microsecond=0)


def a_utc(dt: datetime) -> datetime:
    """Convierte a UTC; un datetime naive se interpreta como UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_utc(dt: datetime) -> str:
    """Formato de almacenamiento: ``AAAA-MM-DDTHH:MM:SSZ``."""
    return a_utc(dt).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def ahora_iso() -> str:
    return iso_utc(ahora_utc())


def parse_iso(valor: str) -> datetime:
    """Lee un sello ISO 8601 (con ``Z`` u offset) y lo devuelve aware en UTC."""
    return a_utc(datetime.fromisoformat(valor))


def a_madrid(dt: datetime | str, zona: str = ZONA_POR_DEFECTO) -> datetime:
    """Convierte un instante (datetime o cadena ISO) a la zona de presentación."""
    if isinstance(dt, str):
        dt = parse_iso(dt)
    return a_utc(dt).astimezone(ZoneInfo(zona))


def hoy_en(zona: str = ZONA_POR_DEFECTO) -> date:
    """Fecha de hoy en la zona de presentación."""
    return a_madrid(ahora_utc(), zona).date()


def fecha_leida(valor: str | None) -> date | None:
    """Fecha ``AAAA-MM-DD`` leída de un documento; None si falta o no es válida."""
    try:
        return date.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def fmt_madrid(
    dt: datetime | str | None, zona: str = ZONA_POR_DEFECTO, formato: str = "%d/%m/%Y %H:%M"
) -> str:
    """Texto para pantalla en hora local; cadena vacía si no hay valor."""
    if dt is None or dt == "":
        return ""
    return a_madrid(dt, zona).strftime(formato)


def fmt_madrid_con_utc(dt: datetime | str, zona: str = ZONA_POR_DEFECTO) -> str:
    """``30/09/2026 12:00 (10:00 UTC)``: hora local con la UTC entre paréntesis (cabecera del PDF)."""
    if isinstance(dt, str):
        dt = parse_iso(dt)
    return f"{fmt_madrid(dt, zona)} ({a_utc(dt):%H:%M} UTC)"

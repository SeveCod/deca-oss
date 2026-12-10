"""docs/CONFIGURACION.md nombra todos los campos de ``Settings`` (CONTRIBUTING lo exige; así no se desalinean en
silencio)."""
from __future__ import annotations

import re
from pathlib import Path

from deca.config import Settings

RAIZ = Path(__file__).parent.parent


def test_configuracion_md_nombra_todos_los_campos() -> None:
    texto = (RAIZ / "docs" / "CONFIGURACION.md").read_text(encoding="utf-8")
    nombrados = set(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", texto))
    faltan = sorted(c.upper() for c in Settings.model_fields if c.upper() not in nombrados)
    assert not faltan, f"faltan en docs/CONFIGURACION.md: {faltan}"


# Valores del ejemplo que a propósito no son el valor por defecto: un marcador, la ruta de la instalación con
# systemd y un ejemplo comentado de un ajuste que por defecto no existe.
_EJEMPLO_DISTINTO = {"SECRET_KEY", "DATA_DIR", "PESO_MAX_CARGA_KG"}


def test_el_ejemplo_de_entorno_lleva_los_valores_por_defecto() -> None:
    """Quien copia el fichero de ejemplo sin tocarlo obtiene lo mismo que sin él (y lo que dice CONFIGURACION)."""
    texto = (RAIZ / ".env.example").read_text(encoding="utf-8")
    distintos = []
    for clave, valor in re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=(.*)$", texto, re.MULTILINE):
        if clave in _EJEMPLO_DISTINTO:
            continue
        defecto = Settings.model_fields[clave.lower()].default
        if isinstance(defecto, int | float) and not isinstance(defecto, bool):
            igual = float(valor) == float(defecto)
        else:
            igual = valor.strip() == str(defecto)
        if not igual:
            distintos.append(f"{clave}: ejemplo {valor!r}, por defecto {defecto!r}")
    assert not distintos, distintos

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

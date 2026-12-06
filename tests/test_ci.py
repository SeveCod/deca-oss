"""Las acciones de terceros de la CI van fijadas por SHA de commit: una etiqueta (``@v4``) se puede mover."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

FLUJOS = sorted((Path(__file__).parent.parent / ".github" / "workflows").glob("*.y*ml"))


def test_hay_flujos() -> None:
    assert FLUJOS


@pytest.mark.parametrize("flujo", FLUJOS, ids=lambda p: p.name)
def test_acciones_fijadas_por_sha(flujo: Path) -> None:
    usos = re.findall(r"^\s*-?\s*uses:\s*(\S+)", flujo.read_text(encoding="utf-8"), re.MULTILINE)
    sueltas = [u for u in usos if not u.startswith("./") and not re.search(r"@[0-9a-f]{40}$", u)]
    assert not sueltas, f"acciones sin fijar por SHA: {sueltas}"

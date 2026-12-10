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


def test_la_version_de_python_es_la_misma_en_local_ci_e_imagen() -> None:
    """README, CONTRIBUTING y CLAUDE.md prometen Python 3.12: ``uv sync`` lo toma de ``.python-version`` (sin él
    elegiría la más nueva instalada), la CI lo fija y la imagen parte de ``python:3.12``."""
    raiz = Path(__file__).parent.parent
    local = (raiz / ".python-version").read_text(encoding="utf-8").strip()
    ci = re.search(r'python-version:\s*"([\d.]+)"', (raiz / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    imagen = re.search(r"^FROM python:([\d.]+)-", (raiz / "Dockerfile").read_text("utf-8"), re.MULTILINE)
    assert ci and imagen and local == ci.group(1) == imagen.group(1) == "3.12"

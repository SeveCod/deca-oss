"""ARCHITECTURE.md: ``deca/extraccion/`` es infraestructura sin dominio y de ``deca`` solo importa ``config``; y el
esquema de lectura de la foto no pide el NIF ni el domicilio del cargador (salen siempre de su ficha)."""
from __future__ import annotations

import ast
from pathlib import Path

from deca.extraccion.esquema import JSON_SCHEMA

EXTRACCION = Path(__file__).parent.parent / "deca" / "extraccion"


def test_extraccion_solo_importa_config_de_deca() -> None:
    ajenos: list[str] = []
    for fichero in EXTRACCION.glob("*.py"):
        for nodo in ast.walk(ast.parse(fichero.read_text(encoding="utf-8"))):
            nombres = [nodo.module or ""] if isinstance(nodo, ast.ImportFrom) and nodo.level == 0 else (
                [a.name for a in nodo.names] if isinstance(nodo, ast.Import) else [])
            ajenos += [f"{fichero.name}: {n}" for n in nombres
                       if (n == "deca" or n.startswith("deca.")) and n != "deca.config"
                       and not n.startswith("deca.extraccion")]
    assert not ajenos, ajenos


def test_el_esquema_de_la_foto_no_pide_nif_ni_domicilio() -> None:
    campos = " ".join(JSON_SCHEMA["properties"]).lower()
    assert "nif" not in campos and "domicilio" not in campos

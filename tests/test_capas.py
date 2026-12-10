"""ARCHITECTURE.md: ``deca/extraccion/`` es infraestructura sin dominio y de ``deca`` solo importa ``config`` y
``numeros``; y el esquema de lectura de la foto no pide el NIF ni el domicilio del cargador (salen siempre de
su ficha)."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from deca.extraccion.esquema import JSON_SCHEMA

EXTRACCION = Path(__file__).parent.parent / "deca" / "extraccion"


def test_extraccion_solo_importa_config_de_deca() -> None:
    ajenos: list[str] = []
    for fichero in EXTRACCION.glob("*.py"):
        for nodo in ast.walk(ast.parse(fichero.read_text(encoding="utf-8"))):
            nombres = [nodo.module or ""] if isinstance(nodo, ast.ImportFrom) and nodo.level == 0 else (
                [a.name for a in nodo.names] if isinstance(nodo, ast.Import) else [])
            ajenos += [f"{fichero.name}: {n}" for n in nombres
                       if (n == "deca" or n.startswith("deca.")) and n not in ("deca.config", "deca.numeros")
                       and not n.startswith("deca.extraccion")]
    assert not ajenos, ajenos


def test_el_esquema_de_la_foto_no_pide_nif_ni_domicilio() -> None:
    campos = " ".join(JSON_SCHEMA["properties"]).lower()
    assert "nif" not in campos and "domicilio" not in campos


def test_formulario_y_lectura_leen_los_pesos_igual() -> None:
    """Un solo sitio para el número a la española: antes la regla del punto de miles estaba copiada en los dos."""
    from deca.extraccion.openrouter import normalizar_peso
    from deca.models import peso_de_formulario

    for texto, kg in (("24.500", "24500"), ("24.500,5", "24500.5"), ("24.5", "24.5"), ("1.234.567", "1234567")):
        assert peso_de_formulario(texto) == kg
        assert float(normalizar_peso(f"{texto} kg") or "nan") == float(kg)
    # A la inglesa no se adivina: queda en blanco para revisar (antes del módulo común, la lectura ya lo hacía así)
    for raro in ("24,500.00", "1,234.5", "24.5,3", "1,2,3"):
        assert normalizar_peso(f"{raro} kg") is None
        with pytest.raises(ValueError):
            float(peso_de_formulario(raro))

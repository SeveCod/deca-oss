"""Números escritos a la española (coma decimal, punto de miles). Sin dominio: lo usan ``models`` (formularios)
y ``extraccion`` (lo que lee el modelo de visión), para que un «24.500» sean 24 500 kg en los dos sitios."""

from __future__ import annotations

import re

# Punto de miles solo en grupos de tres cifras: «24.500» son 24500, pero «24.5» es veinticuatro y medio
_MILES_PUNTO = re.compile(r"^\d{1,3}(\.\d{3})+$")


def con_punto_decimal(texto: str) -> str:
    """«24.500,5» → «24500.5», «24.500» → «24500», «24500.5» igual. No valida que sea un número: lo que no
    sigue la convención (p. ej. «24,500.00», a la inglesa) se devuelve tal cual y falla al convertirlo, en vez de
    leerse como un peso mil veces menor."""
    t = texto.strip()
    if "," in t:
        entero, _, decimal = t.partition(",")
        if (entero == "" or entero.isdigit() or _MILES_PUNTO.match(entero)) and decimal.isdigit():
            return f"{entero.replace('.', '')}.{decimal}"
        return t
    if _MILES_PUNTO.match(t):
        return t.replace(".", "")
    return t

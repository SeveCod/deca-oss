"""Coherencia de una línea de envío con el histórico (propuesta B).

Solo marca para la revisión humana: nunca cambia un valor ni impide generar. Funciones puras: los valores
conocidos los reúne ``decas.valores_conocidos``.

Origen, destino y naturaleza se comparan de forma tolerante: ``normalizar`` (minúsculas, sin tildes ni signos
ni palabras vacías) y ``similitud`` contra lo ya usado. Igual tras normalizar → nada; parecido (≥ umbral) →
sugerencia de un toque con la grafía conocida, que solo se aplica si la persona la pulsa; nada parecido →
aviso «no visto antes».
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from deca.models import normalizar_nombre, peso_de_formulario

NO_VISTO = "no aparece en ningún DeCA anterior: compruébalo"
# Mínimo fijo: por debajo casi siempre son toneladas escritas como kg. El máximo es la carga útil de la tractora
# del DeCA (``vehiculos.carga_util_max_kg``) o, si no la tiene, ``Settings.peso_max_carga_kg``. Es la única regla
# de peso: el confirm de app.js lista lo marcado aquí y, al cambiar de tractora, app.js la pide al servidor.
PESO_MIN_KG = 100.0
CAMPOS_TEXTO: tuple[str, ...] = ("origen", "destino", "naturaleza")
# Contención (todas las palabras de un texto en el otro) solo cuenta si el contenido dice algo: el nombre de
# un municipio solo está en muchas direcciones distintas
MIN_PALABRAS_CONTENCION = 2

# Palabras que no distinguen un lugar o una mercancía de otro (castellano y gallego de los albaranes)
PALABRAS_VACIAS = frozenset({
    "puerto", "porto", "terminal", "muelle", "peirao", "de", "del", "do", "da", "dos", "das", "la", "el", "los",
    "las", "o", "a", "os", "as", "y", "e", "en", "al", "poligono", "pol", "industrial", "ind", "calle", "c",
    "rua", "avenida", "avda", "av", "s", "sn", "km", "n", "no", "num", "sa", "sl", "slu",
})
_UNIR = re.compile(r"[.'´`]")  # «T.M.G.A.» → «TMGA»; «s/n» se separa en «s» y «n», palabras vacías

# Por campo de ``CAMPOS_TEXTO``: clave ``normalizar()`` → grafía tal cual (la que se sugiere)
Conocidos = Mapping[str, Mapping[str, str]]


@dataclass(frozen=True)
class Revision:
    """Lo que la revisión humana debe mirar en una línea: avisos (``campo → motivo``) y sugerencias de un
    toque (``campo → valor conocido``)."""

    avisos: dict[str, str] = field(default_factory=dict)
    sugerencias: dict[str, str] = field(default_factory=dict)


def normalizar(texto: Any) -> str:
    """Minúsculas, sin tildes, sin signos y sin palabras vacías; palabras separadas por un espacio."""
    palabras = normalizar_nombre(_UNIR.sub("", str(texto or ""))).lower().split()
    return " ".join(p for p in palabras if p not in PALABRAS_VACIAS)


def catalogo(valores: Iterable[str]) -> dict[str, str]:
    """``{normalizar(v): v}``; ante dos grafías de lo mismo, la primera (el llamador las da por recencia)."""
    salida: dict[str, str] = {}
    for v in valores:
        clave = normalizar(v)
        if clave and clave not in salida:
            salida[clave] = v.strip()
    return salida


def similitud(a: str, b: str) -> float:
    """0..1 entre dos textos ya normalizados. Si las palabras de uno están todas en el otro y son al menos
    ``MIN_PALABRAS_CONTENCION``, 1. Si no, se comparan solo las palabras que no comparten: las comunes
    («ganaderia», el pueblo) no inflan la nota, y una errata («porino»/«porrino») sí se parece."""
    pa, pb = set(a.split()), set(b.split())
    if not pa or not pb:
        return 0.0
    menor = min(pa, pb, key=len)
    if (pa <= pb or pb <= pa) and len(menor) >= MIN_PALABRAS_CONTENCION:
        return 1.0
    return SequenceMatcher(None, " ".join(sorted(pa - pb)), " ".join(sorted(pb - pa))).ratio()


def _peso(texto: Any) -> float | None:
    """Misma convención que el formulario (``models.peso_de_formulario``): «24.500» son 24 500 kg."""
    try:
        return float(peso_de_formulario(str(texto or "")))
    except ValueError:
        return None


def revisar_envio(
    envio: Mapping[str, Any], conocidos: Conocidos, peso_max_kg: float | None, umbral: float,
) -> Revision:
    """Avisos y sugerencias de una línea. Nunca modifica ``envio``.

    - origen, destino, naturaleza: ver el docstring del módulo. Sin valor comparable o sin histórico de ese
      campo, ni aviso ni sugerencia.
    - peso_kg: ``aviso_peso``.
    """
    revision = Revision()
    for campo in CAMPOS_TEXTO:
        vistos = conocidos.get(campo, {})
        clave = normalizar(envio.get(campo))
        if not clave or not vistos or clave in vistos:
            continue
        mejor = max(vistos, key=lambda k: similitud(clave, k))  # empate: el primero (el más reciente)
        if similitud(clave, mejor) >= umbral:
            revision.sugerencias[campo] = vistos[mejor]
        else:
            revision.avisos[campo] = NO_VISTO
    aviso = aviso_peso(envio, peso_max_kg)
    if aviso:
        revision.avisos["peso_kg"] = aviso
    return revision


def _otra_magnitud(envio: Mapping[str, Any]) -> bool:
    return bool(str(envio.get("magnitud_alternativa") or "").strip())


def aviso_peso(envio: Mapping[str, Any], peso_max_kg: float | None) -> str | None:
    """Aviso del peso de una línea: por debajo de ``PESO_MIN_KG`` o por encima de ``peso_max_kg`` (carga útil;
    ``None`` = sin máximo). Una línea en otra magnitud (art. 6.d) no se mira."""
    peso = None if _otra_magnitud(envio) else _peso(envio.get("peso_kg"))
    if peso is None:
        return None
    if peso < PESO_MIN_KG:
        return f"menos de {PESO_MIN_KG:g} kg: ¿eran toneladas?"
    if peso_max_kg is not None and peso > peso_max_kg:
        return f"supera {peso_max_kg:g} kg de carga útil: compruébalo"
    return None


def aviso_suma(envios: Iterable[Mapping[str, Any]], peso_max_kg: float | None) -> str | None:
    """Aviso de la suma de los pesos de todas las líneas del DeCA si pasa de ``peso_max_kg``. Solo con dos o
    más líneas con peso (con una, ya avisa la línea). Las líneas en otra magnitud no suman, y el aviso lo dice."""
    if peso_max_kg is None:
        return None
    envios = list(envios)
    pesos = [p for e in envios if not _otra_magnitud(e) and (p := _peso(e.get("peso_kg"))) is not None]
    total = sum(pesos)
    if len(pesos) < 2 or total <= peso_max_kg:
        return None
    aviso = f"La suma de los envíos, {total:g} kg, supera {peso_max_kg:g} kg de carga útil: compruébalo"
    fuera = sum(_otra_magnitud(e) for e in envios)
    if fuera:
        aviso += f" (no cuenta{'n' if fuera > 1 else ''} {fuera} línea{'s' if fuera > 1 else ''} en otra magnitud)"
    return aviso

"""Fusión de las lecturas de varias fotos del mismo envío en un único resultado."""

from __future__ import annotations

from deca.extraccion.esquema import CAMPOS, CampoExtraido, ExtraccionResult

_RANGO = {"alta": 3, "media": 2, "baja": 1}


def fusionar(resultados: list[ExtraccionResult]) -> ExtraccionResult:
    """Por campo, el de mayor confianza con valor no nulo; empate → el primero.

    Notas concatenadas, modelo del primero y ``respaldo`` si alguna lo es. Los resultados con
    error solo cuentan si todos fallaron
    (entonces se devuelve vacío con los errores unidos).
    """
    if not resultados:
        return ExtraccionResult.vacio(error="No hay fotos que leer")

    modelo = resultados[0].modelo
    validos = [r for r in resultados if r.error is None]
    if not validos:
        errores = "; ".join(dict.fromkeys(r.error for r in resultados if r.error))
        return ExtraccionResult.vacio(error=errores, modelo=modelo)

    campos: dict[str, CampoExtraido] = {}
    for nombre in CAMPOS:
        mejor: CampoExtraido | None = None
        for r in validos:
            campo: CampoExtraido = getattr(r, nombre)
            if campo.valor is None:
                continue
            # Estrictamente mayor: en empate se conserva el primero
            if mejor is None or _RANGO[campo.confianza] > _RANGO[mejor.confianza]:
                mejor = campo
        campos[nombre] = mejor or CampoExtraido(valor=None, confianza="baja")

    notas = " | ".join(r.notas for r in validos if r.notas) or None
    # Si alguna foto la leyó el modelo de respaldo, la fusión lo dice (la respuesta del bot avisa)
    return ExtraccionResult(**campos, notas=notas, modelo=modelo, respaldo=any(r.respaldo for r in validos))

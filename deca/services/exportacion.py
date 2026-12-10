"""Exportación de viajes para un sistema de gestión externo, TMS (contrato ``deca-portes/1``). Solo lectura:
no marca nada.

Un objeto por ``numero``: su última versión con el estado real (también ``anulado``), para que el TMS
se entere de las anulaciones; filtra él al listar. Los borradores quedan fuera antes de elegir la versión
máxima (llevan ``BORRADOR-…`` hasta generarse, y un borrador anulado lo conserva), y el rango de fechas
se aplica después, porque una modificación puede mover ``fecha_transporte``.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from deca.services.decas import PREFIJO_BORRADOR
from deca.tiempo import ahora_iso

CONTRATO = "deca-portes/1"

_SQL_DECAS = """
SELECT d.id, d.numero, d.version, d.estado, d.fecha_transporte, d.matricula_tractora,
       d.matricula_semirremolque, COALESCE(d.cargador_razon_social, c.razon_social) AS cargador,
       COALESCE(d.cargador_nif, c.nif) AS cargador_nif
FROM decas d JOIN cargadores c ON c.id = d.cargador_id
WHERE d.numero NOT LIKE ? || '%'
  AND d.version = (SELECT MAX(v.version) FROM decas v WHERE v.numero = d.numero)
  AND d.fecha_transporte BETWEEN ? AND ?
ORDER BY d.fecha_transporte, d.numero
"""

_CAMPOS_ENVIO = ("orden", "origen", "destino", "naturaleza", "peso_kg", "magnitud_alternativa", "numero_albaran")


def viajes(conn: sqlite3.Connection, desde: date, hasta: date) -> dict[str, Any]:
    """Payload ``deca-portes/1`` de los DeCA con ``fecha_transporte`` en [desde, hasta]."""
    filas = conn.execute(_SQL_DECAS, (PREFIJO_BORRADOR, desde.isoformat(), hasta.isoformat())).fetchall()
    envios: dict[int, list[dict[str, Any]]] = {f["id"]: [] for f in filas}
    if envios:
        marcas = ",".join("?" * len(envios))
        for e in conn.execute(
            f"SELECT deca_id, {', '.join(_CAMPOS_ENVIO)} FROM envios WHERE deca_id IN ({marcas})"
            " ORDER BY deca_id, orden", tuple(envios),
        ):
            envios[e["deca_id"]].append({k: e[k] for k in _CAMPOS_ENVIO})
    return {
        "contrato": CONTRATO,
        "generado_en": ahora_iso(),
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "decas": [
            {k: f[k] for k in f.keys() if k != "id"} | {"envios": envios[f["id"]]}
            for f in filas
        ],
    }

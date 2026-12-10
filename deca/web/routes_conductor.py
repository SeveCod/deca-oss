"""Vista móvil del conductor: tarjetas grandes con sus DeCA de hoy (propios y de terceros) y los de
otros días que siguen sin cerrar."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from deca.config import Settings
from deca.models import Usuario
from deca.services import decas, fichas, terceros
from deca.services.captura import hoy_madrid
from deca.web.deps import get_conn, get_settings, render, usuario_actual

router = APIRouter()


@router.get("/conductor")
def conductor(
    request: Request,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    hoy = hoy_madrid(settings)
    # La misma lista que /hoy del bot (decas.del_conductor) y, delante, los borradores de hoy para terminarlos
    lista = decas.del_conductor(conn, usuario.id, hoy)
    borradores = decas.buscar(conn, desde=hoy, hasta=hoy, estado="borrador", conductor_id=usuario.id)
    de_hoy = borradores + [d for d in reversed(lista) if d.fecha_transporte == hoy]  # el más nuevo arriba, como antes
    anteriores = [d for d in lista if d.fecha_transporte != hoy]
    cargadores = {c.id: c.razon_social for c in fichas.listar_cargadores(conn, solo_activos=False)}
    # Primer envío de cada tarjeta para enseñar «origen → destino»
    envios = {d.id: decas.obtener(conn, d.id)[1][:1] for d in (*de_hoy, *anteriores)}
    ajenos = terceros.de_hoy(conn, settings, usuario)
    return render(
        request, "conductor/inicio.html",
        {"de_hoy": de_hoy, "anteriores": anteriores, "cargadores": cargadores, "hoy": hoy, "envios": envios,
         "ajenos": ajenos},
        usuario=usuario,
    )

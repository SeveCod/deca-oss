"""Bot de Telegram en la web: webhook (sin sesión, protegido por secreto) y página «Vincular Telegram».

El webhook contesta ``{"ok": true}`` al momento y deja el trabajo (que puede llamar a la Bot API)
en ``BackgroundTasks``. Si el bot está desactivado, o el secreto de la ruta o la cabecera
``X-Telegram-Bot-Api-Secret-Token`` no coinciden, responde 404 como si la ruta no existiera.
"""

from __future__ import annotations

import hmac
import json
import logging
import sqlite3

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse, Response

from deca.config import Settings
from deca.models import Usuario
from deca.services import fichas, telegram
from deca.web.deps import get_conn, get_settings, render, usuario_actual

log = logging.getLogger("deca.web")
router = APIRouter()


def _igual(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


@router.post("/telegram/webhook/{secret}")
async def webhook(
    secret: str, request: Request, background: BackgroundTasks, settings: Settings = Depends(get_settings)
) -> Response:
    cabecera = request.headers.get("x-telegram-bot-api-secret-token", "")
    if (not settings.telegram_activo or not _igual(secret, settings.telegram_webhook_secret)
            or not _igual(cabecera, settings.telegram_webhook_secret)):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    try:
        update = json.loads(await request.body())
    except ValueError:
        update = None
    if isinstance(update, dict):
        background.add_task(telegram.procesar_update_en_segundo_plano, settings, update)
    else:
        log.warning("Update de Telegram que no es un objeto JSON: se ignora")
    return JSONResponse({"ok": True})


@router.get("/mi-telegram")
def mi_telegram(
    request: Request,
    usuario: Usuario = Depends(usuario_actual),
    conn: sqlite3.Connection = Depends(get_conn),
    settings: Settings = Depends(get_settings),
) -> Response:
    codigo = fichas.obtener_o_crear_codigo_telegram(conn, usuario.id)
    return render(
        request, "mi_telegram.html",
        {"codigo": codigo, "vinculado": bool(usuario.telegram_chat_id), "bot": settings.telegram_bot_username},
        usuario=usuario,
    )

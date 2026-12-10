"""PIN con scrypt (stdlib) y sesión en cookie firmada con itsdangerous.

Las dependencias FastAPI (usuario_actual, requiere_oficina) viven en ``deca.web.deps``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from typing import Any

from itsdangerous import BadData, URLSafeTimedSerializer

from deca.config import Settings
from deca.models import Usuario

_N, _R, _P = 2**14, 8, 1
_SAL_SESION = "deca-sesion"


def _scrypt(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)


def hash_pin(pin: str) -> str:
    """Devuelve ``scrypt$<salt_hex>$<hash_hex>`` con salt aleatorio de 16 bytes."""
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(pin, salt).hex()}"


def verify_pin(pin: str, pin_hash: str) -> bool:
    """Comprueba el PIN en tiempo constante; un hash mal formado devuelve False."""
    try:
        esquema, salt_hex, hash_hex = pin_hash.split("$")
        if esquema != "scrypt":
            return False
        esperado = bytes.fromhex(hash_hex)
        calculado = _scrypt(pin, bytes.fromhex(salt_hex))
    except ValueError:
        return False
    return hmac.compare_digest(calculado, esperado)


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt=_SAL_SESION)


def crear_sesion(usuario: Usuario, settings: Settings) -> str:
    """Token firmado con ``{"uid": id, "rol": rol, "v": sesion_version}`` para la cookie de sesión."""
    return _serializer(settings).dumps({"uid": usuario.id, "rol": usuario.rol, "v": usuario.sesion_version})


def revocar_sesiones(conn: sqlite3.Connection, usuario_id: int) -> None:
    """Invalida todas las cookies del usuario (todos sus dispositivos)."""
    conn.execute("UPDATE usuarios SET sesion_version = sesion_version + 1 WHERE id = ?", (usuario_id,))


def leer_sesion(token: str | None, settings: Settings) -> dict[str, Any] | None:
    """Payload de la sesión, o None si falta, está manipulada o ha caducado."""
    if not token:
        return None
    try:
        datos = _serializer(settings).loads(token, max_age=settings.sesion_dias * 86400)
    except BadData:
        return None
    if not isinstance(datos, dict) or not isinstance(datos.get("uid"), int):
        return None
    return datos


# Dispositivo conocido: cookie firmada que se deja al entrar bien y que dice «desde este navegador ya entró este
# usuario». Con ella, el freno por usuario (pensado para quien rota de IP) no se aplica: un tercero no puede
# dejar a alguien sin entrar desde su propio móvil. Sigue valiendo el freno por usuario + IP.
_SAL_DISPOSITIVO = "deca-dispositivo"
DIAS_DISPOSITIVO = 365


def crear_dispositivo(usuario: Usuario, settings: Settings) -> str:
    return URLSafeTimedSerializer(settings.secret_key, salt=_SAL_DISPOSITIVO).dumps({"u": usuario.usuario.lower()})


def usuario_del_dispositivo(token: str | None, settings: Settings) -> str | None:
    """Login (en minúsculas) que entró desde este navegador, o None si no hay cookie válida."""
    if not token:
        return None
    try:
        datos = URLSafeTimedSerializer(settings.secret_key, salt=_SAL_DISPOSITIVO).loads(
            token, max_age=DIAS_DISPOSITIVO * 86400)
    except BadData:
        return None
    return datos.get("u") if isinstance(datos, dict) and isinstance(datos.get("u"), str) else None


def autenticar(conn: sqlite3.Connection, usuario: str, pin: str) -> Usuario | None:
    """Usuario activo cuyo PIN coincide, o None (sin distinguir usuario inexistente de PIN malo)."""
    row = conn.execute(
        "SELECT * FROM usuarios WHERE usuario = ? AND activo = 1", (usuario.strip().lower(),)
    ).fetchone()
    if row is None:
        # Se calcula un hash igualmente para no revelar por tiempo si el usuario existe.
        verify_pin(pin, "scrypt$00$00")
        return None
    u = Usuario.from_row(row)
    return u if verify_pin(pin, u.pin_hash) else None

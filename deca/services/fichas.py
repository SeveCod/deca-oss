"""Fichas fijas: cargadores, vehículos y usuarios. Alta, edición, baja lógica y consultas.

Nunca se borra una ficha: los DeCA emitidos la referencian. La baja pone ``activo = 0``.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from typing import Any, get_args

from deca.auth import hash_pin, revocar_sesiones
from deca.db import transaccion
from deca.models import (
    Cargador,
    Rol,
    TipoVehiculo,
    Usuario,
    Vehiculo,
    _DesdeFila,
    nif_espanol_valido,
    normalizar_matricula,
    normalizar_nif,
    peso_de_formulario,
    texto_o_none,
    tiene_forma_de_nif_espanol,
)
from deca.services import auditoria
from deca.tiempo import ahora_iso

_TIPOS = get_args(TipoVehiculo)
_ROLES = get_args(Rol)


class FichaError(ValueError):
    """Dato de ficha inválido."""


class DuplicadoError(FichaError):
    """Ya existe una ficha con ese NIF, matrícula o nombre de usuario."""


class FichaNoEncontrada(LookupError):
    """No existe la ficha pedida."""


def _requerido(nombre: str, valor: str | None) -> str:
    valor = (valor or "").strip()
    if not valor:
        raise FichaError(f"El campo «{nombre}» es obligatorio")
    return valor


def _carga_util(texto: str) -> float | None:
    """Carga útil escrita en la ficha («20.000», «33000»); vacía → None (se usa la general)."""
    if not texto.strip():
        return None
    try:
        kg = float(peso_de_formulario(texto))
    except ValueError:
        raise FichaError("La carga útil máxima debe ser un número de kg") from None
    if not 0 < kg < 100_000:
        raise FichaError("La carga útil máxima debe estar entre 1 y 99 999 kg")
    return kg


def _ejecutar(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...], duplicado: str) -> sqlite3.Cursor:
    """Ejecuta un INSERT/UPDATE de ficha; una clave única repetida pasa a ``DuplicadoError``."""
    try:
        return conn.execute(sql, params)
    except sqlite3.IntegrityError as e:
        if "UNIQUE" in str(e):
            raise DuplicadoError(duplicado) from e
        raise


def _insertar(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...], duplicado: str) -> int:
    cur = _ejecutar(conn, sql, params, duplicado)
    assert cur.lastrowid is not None
    return cur.lastrowid


def _actualizar(
    conn: sqlite3.Connection, tabla: str, id_: int, campos: dict[str, Any], duplicado: str
) -> None:
    if not campos:
        return
    asignaciones = ", ".join(f"{k} = ?" for k in campos)
    cur = _ejecutar(conn, f"UPDATE {tabla} SET {asignaciones} WHERE id = ?", (*campos.values(), id_), duplicado)
    if cur.rowcount == 0:
        raise FichaNoEncontrada(f"{tabla} {id_} no existe")


def _obtener[F: _DesdeFila](conn: sqlite3.Connection, tabla: str, modelo: type[F], etiqueta: str, id_: int) -> F:
    row = conn.execute(f"SELECT * FROM {tabla} WHERE id = ?", (id_,)).fetchone()
    if row is None:
        raise FichaNoEncontrada(f"{etiqueta} {id_} no existe")
    return modelo.from_row(row)


def _fijar_activo[F: _DesdeFila](
    conn: sqlite3.Connection, tabla: str, modelo: type[F], etiqueta: str, id_: int, *, activo: bool
) -> F:
    """Baja lógica o reactivación; ``FichaNoEncontrada`` si no existe."""
    _actualizar(conn, tabla, id_, {"activo": int(activo)}, "")
    return _obtener(conn, tabla, modelo, etiqueta, id_)


# ---------------------------------------------------------------- cargadores


def _nif_cargador(nif: str) -> str:
    """Normalizado y, si tiene forma de NIF español, con su letra o dígito de control. Un NIF extranjero (un IVA
    europeo, p. ej.) se acepta tal cual."""
    v = _requerido("NIF", normalizar_nif(nif))
    if tiene_forma_de_nif_espanol(v) and not nif_espanol_valido(v):
        raise FichaError(f"NIF no válido: «{nif}» (revisa la letra o el dígito de control)")
    return v


def crear_cargador(
    conn: sqlite3.Connection, *, razon_social: str, nif: str, domicilio: str, email: str | None = None
) -> Cargador:
    nif_n = _nif_cargador(nif)
    id_ = _insertar(
        conn,
        "INSERT INTO cargadores (razon_social, nif, domicilio, email, creado_en) VALUES (?, ?, ?, ?, ?)",
        (_requerido("Razón social", razon_social), nif_n, _requerido("Domicilio", domicilio),
         texto_o_none(email), ahora_iso()),
        f"Ya existe un cargador con NIF {nif_n}",
    )
    return obtener_cargador(conn, id_)


def actualizar_cargador(
    conn: sqlite3.Connection,
    cargador_id: int,
    *,
    razon_social: str | None = None,
    nif: str | None = None,
    domicilio: str | None = None,
    email: str | None = None,
) -> Cargador:
    """Actualiza solo los campos que no son None (``email=""`` lo vacía)."""
    campos: dict[str, Any] = {}
    if razon_social is not None:
        campos["razon_social"] = _requerido("Razón social", razon_social)
    if nif is not None:
        campos["nif"] = _nif_cargador(nif)
    if domicilio is not None:
        campos["domicilio"] = _requerido("Domicilio", domicilio)
    if email is not None:
        campos["email"] = texto_o_none(email)
    _actualizar(conn, "cargadores", cargador_id, campos, f"Ya existe un cargador con NIF {campos.get('nif')}")
    return obtener_cargador(conn, cargador_id)


def obtener_cargador(conn: sqlite3.Connection, cargador_id: int) -> Cargador:
    return _obtener(conn, "cargadores", Cargador, "cargador", cargador_id)


_TOKEN_ENLACE = re.compile(r"[A-Za-z0-9_-]{32}")  # formato de secrets.token_urlsafe(24)


def renovar_enlace_cargador(conn: sqlite3.Connection, cargador_id: int) -> str:
    """Enlace privado nuevo para el ejemplar del cargador (art. 8); el anterior deja de valer."""
    token = secrets.token_urlsafe(24)  # 32 caracteres, 192 bits
    _actualizar(conn, "cargadores", cargador_id, {"enlace_token": token}, "")
    return token


def revocar_enlace_cargador(conn: sqlite3.Connection, cargador_id: int) -> None:
    _actualizar(conn, "cargadores", cargador_id, {"enlace_token": None}, "")


def cargador_por_enlace(conn: sqlite3.Connection, token: str) -> Cargador | None:
    """Cargador activo dueño de ese enlace; None si no existe, está revocado o el cargador está de baja."""
    if not _TOKEN_ENLACE.fullmatch(token):
        return None
    row = conn.execute("SELECT * FROM cargadores WHERE enlace_token = ? AND activo = 1", (token,)).fetchone()
    return Cargador.from_row(row) if row else None


def listar_cargadores(conn: sqlite3.Connection, *, solo_activos: bool = True) -> list[Cargador]:
    sql = "SELECT * FROM cargadores" + (" WHERE activo = 1" if solo_activos else "")
    return [Cargador.from_row(r) for r in conn.execute(sql + " ORDER BY razon_social")]


def baja_cargador(conn: sqlite3.Connection, cargador_id: int) -> Cargador:
    return _fijar_activo(conn, "cargadores", Cargador, "cargador", cargador_id, activo=False)


def reactivar_cargador(conn: sqlite3.Connection, cargador_id: int) -> Cargador:
    return _fijar_activo(conn, "cargadores", Cargador, "cargador", cargador_id, activo=True)


# ---------------------------------------------------------------- vehículos


def _vehiculo_existente(conn: sqlite3.Connection, vehiculo_id: int | None) -> int | None:
    """El vehículo habitual de un usuario tiene que ser una ficha existente."""
    if vehiculo_id is not None:
        try:
            obtener_vehiculo(conn, vehiculo_id)
        except FichaNoEncontrada as e:
            raise FichaError(f"El vehículo {vehiculo_id} no existe") from e
    return vehiculo_id


def _cargador_defecto(conn: sqlite3.Connection, cargador_id: int) -> int:
    """El cargador por defecto de un vehículo tiene que ser una ficha existente."""
    try:
        obtener_cargador(conn, cargador_id)
    except FichaNoEncontrada as e:
        raise FichaError(f"El cargador por defecto {cargador_id} no existe") from e
    return cargador_id


def crear_vehiculo(
    conn: sqlite3.Connection,
    *,
    matricula: str,
    tipo: TipoVehiculo,
    autorizacion_especial: str | None = None,
    cargador_defecto_id: int | None = None,
    destino_defecto: str | None = None,
    semirremolque_defecto: str | None = None,
    carga_util_max_kg: str = "",
) -> Vehiculo:
    mat = _requerido("Matrícula", normalizar_matricula(matricula))
    if tipo not in _TIPOS:
        raise FichaError(f"Tipo de vehículo no válido: {tipo}")
    if cargador_defecto_id is not None:
        _cargador_defecto(conn, cargador_defecto_id)
    id_ = _insertar(
        conn,
        "INSERT INTO vehiculos (matricula, tipo, autorizacion_especial, cargador_defecto_id, destino_defecto,"
        " semirremolque_defecto, carga_util_max_kg, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (mat, tipo, texto_o_none(autorizacion_especial), cargador_defecto_id, texto_o_none(destino_defecto),
         normalizar_matricula(semirremolque_defecto) or None, _carga_util(carga_util_max_kg), ahora_iso()),
        f"Ya existe un vehículo con matrícula {mat}",
    )
    return obtener_vehiculo(conn, id_)


def actualizar_vehiculo(
    conn: sqlite3.Connection,
    vehiculo_id: int,
    *,
    matricula: str | None = None,
    tipo: TipoVehiculo | None = None,
    autorizacion_especial: str | None = None,
    cargador_defecto_id: int | None = None,
    quitar_cargador_defecto: bool = False,
    destino_defecto: str | None = None,
    semirremolque_defecto: str | None = None,
    carga_util_max_kg: str | None = None,
) -> Vehiculo:
    """Actualiza los campos no None (``autorizacion_especial=""``, ``destino_defecto=""``,
    ``semirremolque_defecto=""`` o ``carga_util_max_kg=""`` los quitan;
    el cargador por defecto se quita con ``quitar_cargador_defecto=True``)."""
    campos: dict[str, Any] = {}
    if matricula is not None:
        campos["matricula"] = _requerido("Matrícula", normalizar_matricula(matricula))
    if tipo is not None:
        if tipo not in _TIPOS:
            raise FichaError(f"Tipo de vehículo no válido: {tipo}")
        campos["tipo"] = tipo
    if autorizacion_especial is not None:
        campos["autorizacion_especial"] = texto_o_none(autorizacion_especial)
    if cargador_defecto_id is not None:
        campos["cargador_defecto_id"] = _cargador_defecto(conn, cargador_defecto_id)
    elif quitar_cargador_defecto:
        campos["cargador_defecto_id"] = None
    if destino_defecto is not None:
        campos["destino_defecto"] = texto_o_none(destino_defecto)
    if semirremolque_defecto is not None:
        campos["semirremolque_defecto"] = normalizar_matricula(semirremolque_defecto) or None
    if carga_util_max_kg is not None:
        campos["carga_util_max_kg"] = _carga_util(carga_util_max_kg)
    _actualizar(
        conn, "vehiculos", vehiculo_id, campos,
        f"Ya existe un vehículo con matrícula {campos.get('matricula')}",
    )
    return obtener_vehiculo(conn, vehiculo_id)


def obtener_vehiculo(conn: sqlite3.Connection, vehiculo_id: int) -> Vehiculo:
    return _obtener(conn, "vehiculos", Vehiculo, "vehículo", vehiculo_id)


def carga_util(conn: sqlite3.Connection, matricula: str | None) -> float | None:
    """Carga útil máxima (kg) de la ficha con esa matrícula; None si no hay ficha o no la tiene."""
    veh = obtener_vehiculo_por_matricula(conn, matricula) if matricula and matricula.strip() else None
    return veh.carga_util_max_kg if veh is not None else None


def obtener_vehiculo_por_matricula(conn: sqlite3.Connection, matricula: str) -> Vehiculo | None:
    row = conn.execute(
        "SELECT * FROM vehiculos WHERE matricula = ?", (normalizar_matricula(matricula),)
    ).fetchone()
    return Vehiculo.from_row(row) if row else None


def listar_vehiculos(conn: sqlite3.Connection, *, solo_activos: bool = True) -> list[Vehiculo]:
    where = " WHERE activo = 1" if solo_activos else ""
    return [Vehiculo.from_row(r) for r in conn.execute(f"SELECT * FROM vehiculos{where} ORDER BY matricula")]


def baja_vehiculo(conn: sqlite3.Connection, vehiculo_id: int) -> Vehiculo:
    return _fijar_activo(conn, "vehiculos", Vehiculo, "vehículo", vehiculo_id, activo=False)


def reactivar_vehiculo(conn: sqlite3.Connection, vehiculo_id: int) -> Vehiculo:
    return _fijar_activo(conn, "vehiculos", Vehiculo, "vehículo", vehiculo_id, activo=True)


# ---------------------------------------------------------------- usuarios


def validar_pin(pin: str) -> str:
    pin = (pin or "").strip()
    if not (pin.isascii() and pin.isdigit() and 4 <= len(pin) <= 12):  # «²» también es isdigit
        raise FichaError("El PIN debe tener entre 4 y 12 cifras")
    return pin


def crear_usuario(
    conn: sqlite3.Connection,
    *,
    nombre: str,
    usuario: str,
    pin: str,
    rol: Rol,
    vehiculo_habitual_id: int | None = None,
) -> Usuario:
    """El nombre de usuario se guarda en minúsculas; el PIN solo como hash scrypt."""
    login = _requerido("Usuario", usuario).lower()
    if rol not in _ROLES:
        raise FichaError(f"Rol no válido: {rol}")
    id_ = _insertar(
        conn,
        "INSERT INTO usuarios (nombre, usuario, pin_hash, rol, vehiculo_habitual_id, creado_en,"
        " telegram_codigo) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (_requerido("Nombre", nombre), login, hash_pin(validar_pin(pin)), rol,
         _vehiculo_existente(conn, vehiculo_habitual_id), ahora_iso(), nuevo_codigo_telegram(conn)),
        f"Ya existe el usuario {login}",
    )
    return obtener_usuario(conn, id_)


def actualizar_usuario(
    conn: sqlite3.Connection,
    usuario_id: int,
    *,
    nombre: str | None = None,
    usuario: str | None = None,
    rol: Rol | None = None,
    vehiculo_habitual_id: int | None = None,
    quitar_vehiculo_habitual: bool = False,
) -> Usuario:
    campos: dict[str, Any] = {}
    if nombre is not None:
        campos["nombre"] = _requerido("Nombre", nombre)
    if usuario is not None:
        campos["usuario"] = _requerido("Usuario", usuario).lower()
    if rol is not None:
        if rol not in _ROLES:
            raise FichaError(f"Rol no válido: {rol}")
        campos["rol"] = rol
    if vehiculo_habitual_id is not None:
        campos["vehiculo_habitual_id"] = _vehiculo_existente(conn, vehiculo_habitual_id)
    elif quitar_vehiculo_habitual:
        campos["vehiculo_habitual_id"] = None
    _actualizar(conn, "usuarios", usuario_id, campos, f"Ya existe el usuario {campos.get('usuario')}")
    return obtener_usuario(conn, usuario_id)


def cambiar_pin(conn: sqlite3.Connection, usuario_id: int, pin: str) -> Usuario:
    with transaccion(conn):
        _actualizar(conn, "usuarios", usuario_id, {"pin_hash": hash_pin(validar_pin(pin))}, "")
        revocar_sesiones(conn, usuario_id)
    return obtener_usuario(conn, usuario_id)


def restablecer_pin(conn: sqlite3.Connection, usuario: Usuario) -> str:
    """PIN nuevo aleatorio de 6 cifras (lo pide el propio usuario desde su chat de Telegram vinculado):
    cierra sus sesiones abiertas y queda en la auditoría, sin el PIN."""
    pin = f"{secrets.randbelow(10**6):06d}"
    with transaccion(conn):
        cambiar_pin(conn, usuario.id, pin)
        auditoria.registrar(conn, deca_id=None, accion="restablecer_pin_telegram", usuario=usuario,
                            antes=None, despues={"usuario": usuario.usuario})
    return pin


def obtener_usuario(conn: sqlite3.Connection, usuario_id: int) -> Usuario:
    return _obtener(conn, "usuarios", Usuario, "usuario", usuario_id)


def obtener_usuario_por_login(conn: sqlite3.Connection, usuario: str) -> Usuario | None:
    row = conn.execute(
        "SELECT * FROM usuarios WHERE usuario = ?", ((usuario or "").strip().lower(),)
    ).fetchone()
    return Usuario.from_row(row) if row else None


def listar_usuarios(
    conn: sqlite3.Connection, *, solo_activos: bool = True, rol: Rol | None = None
) -> list[Usuario]:
    condiciones, params = [], []
    if solo_activos:
        condiciones.append("activo = 1")
    if rol:
        condiciones.append("rol = ?")
        params.append(rol)
    where = f" WHERE {' AND '.join(condiciones)}" if condiciones else ""
    return [Usuario.from_row(r) for r in conn.execute(f"SELECT * FROM usuarios{where} ORDER BY nombre", params)]


def baja_usuario(conn: sqlite3.Connection, usuario_id: int) -> Usuario:
    return _fijar_activo(conn, "usuarios", Usuario, "usuario", usuario_id, activo=False)


def reactivar_usuario(conn: sqlite3.Connection, usuario_id: int) -> Usuario:
    return _fijar_activo(conn, "usuarios", Usuario, "usuario", usuario_id, activo=True)


# ---------------------------------------------------------------- Telegram (esquema v3)

# Sin 0/O ni 1/I para que el código se pueda dictar y teclear sin dudas
ALFABETO_CODIGO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LONGITUD_CODIGO = 6


def nuevo_codigo_telegram(conn: sqlite3.Connection) -> str:
    """Código aleatorio de 6 caracteres que no usa ningún otro usuario."""
    while True:
        codigo = "".join(secrets.choice(ALFABETO_CODIGO) for _ in range(LONGITUD_CODIGO))
        if conn.execute("SELECT 1 FROM usuarios WHERE telegram_codigo = ?", (codigo,)).fetchone() is None:
            return codigo


def obtener_o_crear_codigo_telegram(conn: sqlite3.Connection, usuario_id: int) -> str:
    """Código de vinculación del usuario; lo crea si aún no tiene (usuarios anteriores a v3)."""
    u = obtener_usuario(conn, usuario_id)
    if u.telegram_codigo:
        return u.telegram_codigo
    codigo = nuevo_codigo_telegram(conn)
    _actualizar(conn, "usuarios", usuario_id, {"telegram_codigo": codigo}, "")
    return codigo


def usuario_por_codigo_telegram(conn: sqlite3.Connection, codigo: str) -> Usuario | None:
    """Usuario activo con ese código (sin distinguir mayúsculas), o None."""
    codigo = (codigo or "").strip().upper()
    if not codigo:
        return None
    row = conn.execute(
        "SELECT * FROM usuarios WHERE activo = 1 AND UPPER(telegram_codigo) = ?", (codigo,)
    ).fetchone()
    return Usuario.from_row(row) if row else None


def usuario_por_chat_telegram(conn: sqlite3.Connection, chat_id: str) -> Usuario | None:
    """Usuario activo vinculado a ese chat, o None (un usuario de baja deja de ver datos)."""
    row = conn.execute(
        "SELECT * FROM usuarios WHERE activo = 1 AND telegram_chat_id = ? ORDER BY id LIMIT 1", (str(chat_id),)
    ).fetchone()
    return Usuario.from_row(row) if row else None


def vincular_telegram(conn: sqlite3.Connection, usuario_id: int, chat_id: str) -> Usuario:
    """Guarda el chat y cambia el código (un código sirve una sola vez). Un chat que estuviera
    vinculado a otro usuario se le quita: un chat, un usuario."""
    with transaccion(conn):
        conn.execute(
            "UPDATE usuarios SET telegram_chat_id = NULL WHERE telegram_chat_id = ? AND id != ?",
            (str(chat_id), usuario_id),
        )
        _actualizar(conn, "usuarios", usuario_id,
                    {"telegram_chat_id": str(chat_id), "telegram_codigo": nuevo_codigo_telegram(conn)}, "")
    return obtener_usuario(conn, usuario_id)


def desvincular_telegram(conn: sqlite3.Connection, usuario_id: int) -> Usuario:
    """Quita el chat y renueva el código, para que el antiguo no sirva para volver a vincularse."""
    _actualizar(conn, "usuarios", usuario_id,
                {"telegram_chat_id": None, "telegram_codigo": nuevo_codigo_telegram(conn)}, "")
    return obtener_usuario(conn, usuario_id)

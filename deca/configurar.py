"""Asistente de configuración: ``python -m deca configurar``.

Escribe el fichero de configuración (``./.env``, o el de ``DECA_CONFIG``: en Docker, ``/data/deca.env``), con
permisos 0600 y de forma atómica, conservando tal cual las líneas que no gestiona; migra la BD y crea el primer
usuario de oficina. Sin ``--forzar`` nunca cambia un valor ya configurado. Los secretos (clave de OpenRouter,
token de Telegram, PIN) nunca entran por argumento ni se registran: por teclado oculto o por variables de entorno.
La ``SECRET_KEY`` no se pide: la app genera una propia (``Settings.asegurar_clave``).
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import re
import secrets
import sqlite3
import sys
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import ValidationError

from deca import db
from deca.config import PLACEHOLDER, Settings, es_origen, escribir_privado, url_http_valida
from deca.models import normalizar_nif

log = logging.getLogger("deca.configurar")

# Caracteres que no se pueden escribir sin ambigüedad en un fichero que leen a la vez python-dotenv, docker compose
# (interpola «$») y systemd (EnvironmentFile): se rechazan en la entrada.
_PROHIBIDOS = re.compile(r'["\\$`\x00-\x1f\x7f]')
_LETRAS_DNI = "TRWAGMYFPDXBNJZSQVHLCKE"
_RE_USUARIO_BOT = re.compile(r"^[A-Za-z0-9_]{5,32}$")


class ConfigError(Exception):
    """Dato que no se puede aceptar; el asistente sale con 1 sin escribir nada."""


def validar_texto(nombre: str, valor: str) -> str:
    valor = valor.strip()
    if _PROHIBIDOS.search(valor):
        raise ConfigError(f"{nombre}: no puede llevar comillas dobles, «\\», «$», «`» ni saltos de línea")
    return valor


def validar_nif(valor: str) -> str:
    """NIF (DNI), NIE o CIF con su carácter de control; devuelve la forma normalizada (``models.normalizar_nif``:
    mayúsculas, sin espacios, guiones ni puntos)."""
    v = normalizar_nif(valor)
    if re.fullmatch(r"\d{8}[A-Z]", v):
        if v[8] == _LETRAS_DNI[int(v[:8]) % 23]:
            return v
    elif re.fullmatch(r"[XYZ]\d{7}[A-Z]", v):
        if v[8] == _LETRAS_DNI[int(str("XYZ".index(v[0])) + v[1:8]) % 23]:
            return v
    elif re.fullmatch(r"[ABCDEFGHJNPQRSUVW]\d{7}[0-9A-J]", v):
        digitos = [int(c) for c in v[1:8]]
        pares = sum(digitos[1::2])
        impares = sum(sum(divmod(d * 2, 10)) for d in digitos[0::2])
        control = (10 - (pares + impares) % 10) % 10
        letra = "JABCDEFGHI"[control]
        if v[0] in "PQRSNW":
            validos = {letra}
        elif v[0] in "ABEH":
            validos = {str(control)}
        else:
            validos = {letra, str(control)}
        if v[8] in validos:
            return v
    raise ConfigError(f"NIF/CIF no válido: «{valor}» (revisa la letra o el dígito de control)")


def validar_base_url(valor: str) -> str:
    v = validar_texto("BASE_URL", valor).rstrip("/")
    if not url_http_valida(v):
        raise ConfigError(f"BASE_URL tiene que empezar por https:// (o http:// en local): «{valor}»")
    if not es_origen(v):
        raise ConfigError(f"BASE_URL es solo el origen, sin ruta (https://deca.example.com): «{valor}»")
    return v


@dataclass(frozen=True)
class _Campo:
    clave: str
    flag: str
    etiqueta: str
    validar: Callable[[str], str] | None = None  # sin validador propio: validar_texto
    defecto: str = ""

    def validado(self, valor: str) -> str:
        return self.validar(valor) if self.validar else validar_texto(self.clave, valor)


CAMPOS = (
    _Campo("EMPRESA_RAZON_SOCIAL", "razon_social", "Razón social del transportista"),
    _Campo("EMPRESA_NIF", "nif", "NIF/CIF del transportista", validar_nif),
    _Campo("EMPRESA_DOMICILIO", "domicilio", "Domicilio del transportista"),
    _Campo("BASE_URL", "base_url", "URL pública de la app", validar_base_url, "http://127.0.0.1:8010"),
    _Campo("APP_NOMBRE", "app_nombre", "Nombre de la app en la interfaz", defecto="DeCA"),
)


# Secretos que se teclean (ocultos) con terminal o salen del entorno sin ella
_SECRETOS = (("OPENROUTER_API_KEY", "Clave de OpenRouter (vacío = sin lectura automática): "),
             ("TELEGRAM_BOT_TOKEN", "Token del bot de Telegram (vacío = sin Telegram): "))
# Todo lo que escribe el asistente: si el entorno del proceso trae otro valor, se avisa de que gana el entorno
_GESTIONADAS = (*(c.clave for c in CAMPOS), *(k for k, _ in _SECRETOS), "TELEGRAM_BOT_USERNAME",
                "TELEGRAM_WEBHOOK_SECRET")


def _configurado(valor: str | None) -> bool:
    return bool(valor and valor.strip() and valor.strip() != PLACEHOLDER)


def url_local(valor: str | None) -> bool:
    """BASE_URL que apunta a esta máquina (la del ejemplo de entorno): vale para probar, pero los QR impresos con
    ella no se abren desde ningún otro sitio."""
    host = urlsplit((valor or "").strip()).hostname or ""
    return host in ("127.0.0.1", "localhost", "::1") or host.endswith(".localhost")


def _ya_configurado(campo: _Campo, valor: str) -> bool:
    """Un BASE_URL local cuenta como provisional: el asistente lo pregunta y ``--base-url`` lo cambia sin --forzar."""
    return _configurado(valor) and not (campo.clave == "BASE_URL" and url_local(valor))


def fusionar_env(texto: str, nuevos: Mapping[str, str]) -> str:
    """Sustituye en ``texto`` las líneas de las claves de ``nuevos`` (y quita sus duplicados) y añade al final las
    que no estaban. El resto de líneas, comentarios incluidos, se conserva byte a byte."""
    pendientes = dict(nuevos)
    salida: list[str] = []
    for linea in texto.splitlines(keepends=True):
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", linea)
        if m and m.group(1) in nuevos:
            if m.group(1) in pendientes:
                salida.append(f'{m.group(1)}="{pendientes.pop(m.group(1))}"\n')
            continue
        salida.append(linea)
    if salida and not salida[-1].endswith("\n"):
        salida[-1] += "\n"
    salida.extend(f'{k}="{v}"\n' for k, v in pendientes.items())
    return "".join(salida)


def _preguntar_valido(preguntar: Callable[[str], str], campo: _Campo, defecto: str) -> str:
    sufijo = f" [{defecto}]" if defecto else ""
    for _ in range(3):
        respuesta = preguntar(f"{campo.etiqueta}{sufijo}: ").strip() or defecto
        if not respuesta:
            print(f"  {campo.etiqueta} es obligatorio.", file=sys.stderr)
            continue
        try:
            return campo.validado(respuesta)
        except ConfigError as e:
            print(f"  {e}", file=sys.stderr)
    raise ConfigError(f"{campo.clave}: demasiados intentos")


def _pin(interactivo: bool, entorno: Mapping[str, str], preguntar_secreto: Callable[[str], str]) -> str:
    if pin := entorno.get("DECA_PIN_OFICINA", "").strip():
        return pin
    if interactivo:
        for _ in range(3):
            pin = preguntar_secreto("PIN del usuario de oficina (4 a 12 cifras): ").strip()
            if pin == preguntar_secreto("Repite el PIN: ").strip():
                return pin
            print("  Los PIN no coinciden.", file=sys.stderr)
        raise ConfigError("Los PIN no coinciden")
    pin = sys.stdin.readline().strip()
    if not pin:
        raise ConfigError("Falta el PIN de oficina: ponlo en DECA_PIN_OFICINA o en la entrada estándar")
    return pin


def _hay_oficina(ruta: Path) -> bool:
    """¿La BD de la configuración actual tiene ya un usuario de oficina? Sin BD, o sin migrar, no."""
    from deca.services import fichas

    try:
        settings = Settings(_env_file=ruta)
    except ValidationError:
        return False
    if not settings.db_path.exists():
        return False
    with closing(db.connect(settings)) as conn:
        try:
            return bool(fichas.listar_usuarios(conn, rol="oficina"))
        except sqlite3.Error:
            return False


def _pin_valido(args: argparse.Namespace, interactivo: bool, entorno: Mapping[str, str],
                preguntar_secreto: Callable[[str], str]) -> str:
    """PIN y usuario de la oficina comprobados ANTES de escribir nada: si no, la configuración quedaba a medias."""
    from deca.services import fichas

    if not (args.usuario_oficina or "").strip():
        raise ConfigError("Falta el nombre del usuario de oficina (--usuario-oficina)")
    try:
        return fichas.validar_pin(_pin(interactivo, entorno, preguntar_secreto))
    except fichas.FichaError as e:
        raise ConfigError(f"PIN de oficina no válido: {e}") from e


def _crear_oficina(args: argparse.Namespace, ruta: Path, pin: str | None) -> Settings:
    from deca.services import fichas

    settings = Settings(_env_file=ruta)
    settings.preparar_directorios()
    with closing(db.connect(settings)) as conn:
        db.migrate(conn)
        if fichas.listar_usuarios(conn, rol="oficina"):
            log.info("Ya hay un usuario de oficina: no se crea otro")
            return settings
        if pin is None:  # al empezar había oficina y ya no (otro proceso tocó la BD a la vez)
            raise ConfigError("No hay usuario de oficina; vuelve a ejecutar el asistente")
        try:
            u = fichas.crear_usuario(conn, nombre=args.nombre_oficina or "Oficina", usuario=args.usuario_oficina,
                                     pin=pin, rol="oficina")
        except fichas.FichaError as e:
            raise ConfigError(f"No se pudo crear el usuario de oficina: {e}") from e
    log.info("Usuario de oficina «%s» creado", u.usuario)
    return settings


def ejecutar(
    args: argparse.Namespace,
    *,
    preguntar: Callable[[str], str] = input,
    preguntar_secreto: Callable[[str], str] = getpass.getpass,
    interactivo: bool | None = None,
    entorno: Mapping[str, str] | None = None,
) -> int:
    entorno = os.environ if entorno is None else entorno
    if interactivo is None:
        interactivo = not args.no_interactivo and sys.stdin.isatty()
    deca_config = entorno.get("DECA_CONFIG", "").strip()
    ruta = Path(args.env or deca_config or ".env")
    try:
        if args.env and deca_config and Path(args.env).resolve() != Path(deca_config).resolve():
            # Settings carga siempre DECA_CONFIG: migraría y crearía la oficina con la configuración de aquel
            raise ConfigError(f"--env {args.env} no es DECA_CONFIG ({deca_config}): usa uno solo de los dos")
        actuales = {k: v or "" for k, v in dotenv_values(ruta, interpolate=False).items()} if ruta.exists() else {}
        nuevos: dict[str, str] = {}
        faltan: list[str] = []
        for campo in CAMPOS:
            actual = actuales.get(campo.clave, "").strip()
            de_cli = getattr(args, campo.flag)
            if de_cli is not None:
                valor = campo.validado(de_cli)
                if _ya_configurado(campo, actual) and valor != actual and not args.forzar:
                    raise ConfigError(f"{campo.clave} ya está configurada en {ruta}; usa --forzar para cambiarla")
            elif _ya_configurado(campo, actual) and not args.forzar:
                continue
            elif interactivo:
                valor = _preguntar_valido(preguntar, campo, actual if _configurado(actual) else campo.defecto)
            elif campo.defecto:
                continue  # sin dato, vale el valor por defecto de la app
            else:
                faltan.append("--" + campo.flag.replace("_", "-"))
                continue
            if valor != actual:
                nuevos[campo.clave] = valor
        if faltan:
            raise ConfigError(f"Faltan datos obligatorios: {', '.join(faltan)}")

        # Con terminal los secretos se teclean (ocultos); sin terminal salen del entorno. Nunca se copia en
        # silencio al fichero una clave que el usuario tenga en su shell.
        for clave, pregunta in _SECRETOS:
            if _configurado(actuales.get(clave)) and not args.forzar:
                continue
            valor = preguntar_secreto(pregunta) if interactivo else entorno.get(clave, "")
            valor = valor.strip()
            if valor:
                nuevos[clave] = validar_texto(clave, valor)

        if nuevos.get("TELEGRAM_BOT_TOKEN") or _configurado(actuales.get("TELEGRAM_BOT_TOKEN")):
            usuario_bot = args.telegram_usuario
            if usuario_bot is None and not _configurado(actuales.get("TELEGRAM_BOT_USERNAME")) and interactivo:
                usuario_bot = preguntar("Usuario del bot de Telegram (p. ej. MiEmpresaDecaBot): ")
            if usuario_bot:
                usuario_bot = usuario_bot.strip().lstrip("@")
                if not _RE_USUARIO_BOT.fullmatch(usuario_bot):
                    raise ConfigError(f"Usuario de bot no válido: «{usuario_bot}»")
                actual_bot = actuales.get("TELEGRAM_BOT_USERNAME", "").strip()
                if _configurado(actual_bot) and usuario_bot != actual_bot and not args.forzar:
                    raise ConfigError(
                        f"TELEGRAM_BOT_USERNAME ya está configurada en {ruta}; usa --forzar para cambiarla"
                    )
                nuevos["TELEGRAM_BOT_USERNAME"] = usuario_bot
            secreto = actuales.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
            if len(secreto) < 32 or not re.fullmatch(r"[A-Za-z0-9_-]+", secreto):
                nuevos["TELEGRAM_WEBHOOK_SECRET"] = secrets.token_hex(32)  # 64 caracteres del juego de Telegram

        pin = None if _hay_oficina(ruta) else _pin_valido(args, interactivo, entorno, preguntar_secreto)

        if nuevos:
            texto = ruta.read_text(encoding="utf-8") if ruta.exists() else ""
            escribir_privado(ruta, fusionar_env(texto, nuevos))
            log.info("Configuración guardada en %s (%d valores nuevos)", ruta, len(nuevos))
        else:
            log.info("Nada que cambiar en %s", ruta)
        escritos = {**actuales, **nuevos}
        for clave in _GESTIONADAS:
            if clave in entorno and clave in escritos and entorno[clave] != escritos[clave]:
                log.warning("La variable de entorno %s tiene otro valor y gana al fichero %s: quítala del "
                            "entorno (o del .env de docker compose) para que valga la del asistente", clave, ruta)

        settings = _crear_oficina(args, ruta, pin)
    except ConfigError as e:
        log.error("%s", e)
        return 1
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        log.error("Asistente cancelado")
        return 1
    if not settings.empresa_completa:
        log.warning("Faltan datos del transportista: sin ellos no se puede emitir ningún DeCA")
    if url_local(settings.base_url):
        log.warning("BASE_URL es %s: los QR y las URL de descarga apuntarán a esta máquina y no se abrirán desde "
                    "fuera. Para producción, pasa la URL pública con --base-url", settings.base_url)
    log.info("Hecho. Reinicia la app para aplicar la configuración (docker compose restart o "
             "systemctl restart deca)")
    return 0


def registrar_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    s = sub.add_parser(
        "configurar",
        help="Asistente: escribe la configuración, migra la BD y crea el primer usuario de oficina",
        description="Sin terminal (Docker, CI) toma los datos de las opciones y los secretos de las variables "
                    "OPENROUTER_API_KEY, TELEGRAM_BOT_TOKEN y DECA_PIN_OFICINA (o el PIN por la entrada estándar).",
    )
    s.add_argument("--razon-social", dest="razon_social")
    s.add_argument("--nif", help="NIF o CIF del transportista (se comprueba el carácter de control)")
    s.add_argument("--domicilio")
    s.add_argument("--base-url", dest="base_url", help="URL pública, p. ej. https://deca.example.com")
    s.add_argument("--app-nombre", dest="app_nombre", help="Nombre en la interfaz (por defecto, DeCA)")
    s.add_argument("--telegram-usuario", dest="telegram_usuario", help="Usuario del bot (sin @)")
    s.add_argument("--usuario-oficina", dest="usuario_oficina", default="oficina")
    s.add_argument("--nombre-oficina", dest="nombre_oficina")
    s.add_argument("--env", help="Fichero a escribir (por defecto, DECA_CONFIG o ./.env)")
    s.add_argument("--forzar", action="store_true", help="Permite cambiar valores ya configurados")
    s.add_argument("--no-interactivo", dest="no_interactivo", action="store_true",
                   help="No pregunta nada aunque haya terminal")
    s.set_defaults(func=ejecutar)

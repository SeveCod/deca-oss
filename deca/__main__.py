"""CLI de DeCA: ``python -m deca {serve,migrate,crear-usuario,tarea-diaria,backup,backup-externo,republicar,
telegram-webhook,telegram-probar,telegram-cola,vigilar,releer-tercero,configurar,estado}`` (detalle en ``--help``).

Códigos de salida: 0 bien, 1 error de dominio o de datos, 2 uso incorrecto (argparse).
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

from deca import configurar, db
from deca.config import Settings
from deca.models import Rol
from deca.services.decas import DecaError
from deca.tiempo import ahora_utc, iso_utc

log = logging.getLogger("deca.cli")

EXIT_OK = 0
EXIT_ERROR = 1


def _puerto(valor: str) -> int:
    """Tipo de ``--port``: argparse sale con 2 y un mensaje claro en vez del traceback de uvicorn."""
    if not (valor.isascii() and valor.isdigit() and 1 <= int(valor) <= 65535):
        raise argparse.ArgumentTypeError(f"«{valor}» no es un puerto: tiene que ser un número entre 1 y 65535")
    return int(valor)


def _avisar_deca_config() -> None:
    """Solo al arrancar la app y en ``estado`` (no en cada cron): en Docker ``DECA_CONFIG`` viene fijada y el
    fichero no existe hasta pasar ``configurar`` o si todo va por entorno."""
    extra = os.environ.get("DECA_CONFIG", "").strip()
    if extra and not Path(extra).is_file():
        log.warning("DECA_CONFIG=%s no existe: se usan solo el entorno y .env (si aún no has configurado la app, "
                    "ejecuta `python -m deca configurar`)", extra)


def _avisar_sin_alertas(settings: Settings) -> None:
    """Sin Telegram ni ``HEARTBEAT_URL``, lo que detecta ``vigilar`` (tareas o copias paradas, lectura caída) solo
    queda en el log de la máquina: nadie se entera. Se dice al arrancar y en ``estado``."""
    if not settings.canales_de_alerta:
        log.warning("Las alertas no salen de la máquina: configura HEARTBEAT_URL (monitor externo) o el bot de "
                    "Telegram (docs/INSTALL.md, «Monitor y alertas»)")
    elif not settings.heartbeat_url:  # Telegram lo manda vigilar: si se para vigilar (o tareas), nadie avisa
        log.warning("Sin HEARTBEAT_URL nadie avisa si se paran las tareas o la propia vigilancia: configura un "
                    "monitor de latidos (docs/INSTALL.md, «Monitor y alertas»)")
    certificado = settings.backup_externo_certificado.strip()
    if not certificado:
        log.warning("Sin BACKUP_EXTERNO_CERTIFICADO solo se copia la BD: los PDF archivados (conservación de un año) "
                    "no tienen copia (docs/INSTALL.md, «Copias»)")
    elif not Path(certificado).is_file():  # p. ej. tras perder el volumen de Docker: la copia completa fallará
        log.warning("No existe el certificado de BACKUP_EXTERNO_CERTIFICADO (%s): no se hace la copia completa",
                    certificado)


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    _avisar_deca_config()
    _avisar_sin_alertas(Settings())
    uvicorn.run(
        "deca.web.app:app", host=args.host, port=args.port, reload=args.reload,
        proxy_headers=True, forwarded_allow_ips=Settings().forwarded_allow_ips,
    )
    return EXIT_OK


def _cmd_migrate(args: argparse.Namespace) -> int:
    settings = Settings()
    settings.preparar_directorios()
    with closing(db.connect(settings)) as conn:
        db.migrate(conn)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    log.info("BD %s en user_version=%s", settings.db_path, version)
    return EXIT_OK


def _cmd_crear_usuario(args: argparse.Namespace) -> int:
    from deca.services import fichas

    pin = args.pin or getpass.getpass("PIN (4 a 12 cifras): ")
    settings = Settings()
    settings.preparar_directorios()
    with closing(db.connect(settings)) as conn:
        db.migrate(conn)
        try:
            u = fichas.crear_usuario(
                conn, nombre=args.nombre or args.usuario, usuario=args.usuario, pin=pin, rol=args.rol
            )
        except fichas.FichaError as e:
            log.error("No se pudo crear el usuario: %s", e)
            return EXIT_ERROR
    log.info("Usuario %s (%s) creado con id %s", u.usuario, u.rol, u.id)
    return EXIT_OK


def _hecha_hoy(settings: Settings, accion: str) -> bool:
    """``--una-vez-al-dia``: el bucle de tareas de Docker guarda «ya hecho hoy» en variables del shell, que se
    pierden al reiniciar el contenedor; la auditoría no. Fecha en UTC, como el resto de horas de las tareas."""
    from deca.services import vigilancia

    if not settings.db_path.exists():
        return False
    with closing(db.connect(settings)) as conn:
        cuando = vigilancia.ultima_ejecucion(conn, accion)
    if cuando is not None and cuando.date() == ahora_utc().date():
        log.info("Ya hecha hoy (%s UTC): no se repite", iso_utc(cuando))
        return True
    return False


def _cmd_tarea_diaria(args: argparse.Namespace) -> int:
    from deca.services import tareas

    settings = Settings()
    if args.una_vez_al_dia and _hecha_hoy(settings, tareas.ACCION_TAREA_DIARIA):
        return EXIT_OK
    with closing(db.connect(settings)) as conn:
        db.migrate(conn)
        resultado = tareas.tarea_diaria(conn, settings)
    log.info("Tarea diaria terminada: %s", resultado)
    return EXIT_OK


def _bd_lista(settings: Settings) -> bool:
    """Los crones no migran: con ``DATA_DIR`` mal puesto crearían una BD vacía y fallarían con «no such table»."""
    if settings.db_path.exists():
        with closing(db.connect(settings)) as conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] > 0:
                return True
    log.error("La BD %s no existe o no está migrada: revisa DATA_DIR o ejecuta `python -m deca migrate`",
              settings.db_path)
    return False


def _cmd_telegram_cola(args: argparse.Namespace) -> int:
    """Cron de cada minuto: envía los avisos pendientes de la cola. Sin Telegram, no hace nada."""
    from deca.services import telegram

    settings = Settings()
    if not _bd_lista(settings):
        return EXIT_ERROR
    with closing(db.connect(settings)) as conn:
        resultado = telegram.procesar_cola(conn, settings)
    if resultado["agotadas"]:
        log.error("Avisos de Telegram agotados tras 5 intentos: %s", resultado["agotadas"])
    return EXIT_OK


def _cmd_vigilar(args: argparse.Namespace) -> int:
    """Cron de cada 5 min: avisa a oficina de fallos (lectura, tareas, copias, login) y, si no hay, manda el latido."""
    from deca.services import vigilancia

    settings = Settings()
    if not _bd_lista(settings):
        return EXIT_ERROR
    with closing(db.connect(settings)) as conn:
        vigilancia.vigilar(conn, settings)
    return EXIT_OK


def _cmd_releer_tercero(args: argparse.Namespace) -> int:
    """Vuelve a leer DeCA de terceros desde su copia guardada (tras un fallo del modelo)."""
    from deca.services import fichas, terceros

    settings = Settings()
    if not _bd_lista(settings):
        return EXIT_ERROR
    with closing(db.connect(settings)) as conn:
        usuario = fichas.obtener_usuario_por_login(conn, args.usuario)
        if usuario is None or usuario.rol != "oficina":
            log.error("El usuario %s no existe o no es de oficina", args.usuario)
            return EXIT_ERROR
        fallos = 0
        for tercero_id in args.id:  # un tercero purgado o inexistente no corta el lote
            try:
                t = terceros.releer(conn, settings, tercero_id, usuario)
            except (DecaError, ValueError, OSError) as e:
                log.error("Tercero %s: %s", tercero_id, e)
                fallos += 1
                continue
            log.info("Tercero %s: %s, albaranes %s", t.id, t.validacion_estado,
                     [e.numero_albaran for e in t.envios])
    return EXIT_ERROR if fallos else EXIT_OK


def _cmd_backup(args: argparse.Namespace) -> int:
    from deca.services import tareas

    settings = Settings()
    if not settings.db_path.exists():
        log.error("No existe la BD %s", settings.db_path)
        return EXIT_ERROR
    if args.una_vez_al_dia and _hecha_hoy(settings, tareas.ACCION_COPIA):
        return EXIT_OK
    fichero = tareas.backup_sqlite(settings, Path(args.destino))
    with closing(db.connect(settings)) as conn:
        tareas.registrar_copia(conn, fichero)
    log.info("Copia creada: %s", fichero)
    return EXIT_OK


def _cmd_backup_externo(args: argparse.Namespace) -> int:
    import subprocess

    from deca.services import tareas

    settings = Settings()
    certificado = (args.certificado or settings.backup_externo_certificado).strip()
    if not certificado:  # el cron y el servicio de tareas la lanzan siempre: sin certificado no hay nada que hacer
        log.info("Copia completa desactivada: falta BACKUP_EXTERNO_CERTIFICADO (docs/INSTALL.md, «Copias»)")
        return EXIT_OK
    if not Path(certificado).is_file():
        log.error("No existe el certificado %s (BACKUP_EXTERNO_CERTIFICADO)", certificado)
        return EXIT_ERROR
    if not settings.db_path.exists():
        log.error("No existe la BD %s", settings.db_path)
        return EXIT_ERROR
    if args.una_vez_al_dia and _hecha_hoy(settings, tareas.ACCION_COPIA_COMPLETA):
        return EXIT_OK
    try:
        fichero = tareas.backup_externo(settings, Path(args.destino), Path(certificado))
    except subprocess.CalledProcessError as e:
        log.error("openssl no pudo cifrar la copia: %s", e.stderr.decode(errors="replace").strip())
        return EXIT_ERROR
    with closing(db.connect(settings)) as conn:
        tareas.registrar_copia(conn, fichero, tareas.ACCION_COPIA_COMPLETA)
    log.info("Copia externa creada: %s", fichero)
    return EXIT_OK


def _cmd_republicar(args: argparse.Namespace) -> int:
    """Tras restaurar una copia completa: rehace los PDF públicos de los DeCA con URL activa desde el archivo."""
    from deca.services import decas

    settings = Settings()
    if not _bd_lista(settings):
        return EXIT_ERROR
    settings.preparar_directorios()
    with closing(db.connect(settings)) as conn:
        publicados, fallos = decas.republicar_activos(conn, settings)
    log.info("PDF públicos rehechos: %d", publicados)
    if fallos:
        log.error("DeCA con URL activa sin PDF archivado válido (ids %s): vuelve a emitirlos (modificar)", fallos)
        return EXIT_ERROR
    return EXIT_OK


def _copia_completa(settings: Settings) -> str:
    certificado = settings.backup_externo_certificado.strip()
    if not certificado:
        return "no"
    return "sí" if Path(certificado).is_file() else "no (falta el certificado)"


def _cmd_estado(args: argparse.Namespace) -> int:
    """Versión y estado de la configuración, sin secretos (lo que ``/healthz`` ya no publica)."""
    settings = Settings()
    _avisar_deca_config()
    _avisar_sin_alertas(settings)
    si_no = {True: "sí", False: "no"}
    sys.stdout.write(
        f"version: {_version()}\n"
        f"empresa_completa: {si_no[settings.empresa_completa]}\n"
        f"telegram: {si_no[settings.telegram_activo]}\n"
        f"alertas: {', '.join(settings.canales_de_alerta) or 'ninguna (solo el log)'}\n"
        f"copia_completa: {_copia_completa(settings)}\n"
        f"lectura_fotos: {si_no[bool(settings.openrouter_api_key.strip())]}\n"
        f"base_url: {settings.base_url}\n"
        f"data_dir: {settings.data_dir}\n"
    )
    if settings.db_path.exists():
        from deca.services import tareas, vigilancia

        with closing(db.connect(settings)) as conn:
            for nombre, accion in (("ultima_tarea_diaria", tareas.ACCION_TAREA_DIARIA),
                                   ("ultima_copia", tareas.ACCION_COPIA),
                                   ("ultima_copia_completa", tareas.ACCION_COPIA_COMPLETA)):
                cuando = vigilancia.ultima_ejecucion(conn, accion)
                sys.stdout.write(f"{nombre}: {iso_utc(cuando) if cuando else 'nunca'}\n")
    return EXIT_OK


def _telegram_activo(settings: Settings) -> bool:
    if not settings.telegram_activo:
        log.error("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_WEBHOOK_SECRET en la configuración")
    return settings.telegram_activo


def _cmd_telegram_webhook(args: argparse.Namespace) -> int:
    from deca.services import telegram

    settings = Settings()
    if not _telegram_activo(settings):
        return EXIT_ERROR
    secreto = settings.telegram_webhook_secret
    url = f"{settings.base_url.rstrip('/')}/telegram/webhook/{secreto}"
    if not telegram.set_webhook(settings, url, secreto):
        log.error("No se pudo registrar el webhook en Telegram (el motivo está en el log deca.telegram)")
        return EXIT_ERROR
    info = telegram.get_webhook_info(settings)
    # La URL registrada lleva el secreto: se redacta antes de mostrarla
    visible = {k: (str(v).replace(secreto, "***") if k == "url" else v) for k, v in info.items()}
    log.info("Webhook registrado: %s", visible)
    return EXIT_OK


def _cmd_telegram_probar(args: argparse.Namespace) -> int:
    from deca.services import fichas, telegram

    settings = Settings()
    if not _telegram_activo(settings):
        return EXIT_ERROR
    with closing(db.connect(settings)) as conn:
        db.migrate(conn)
        u = fichas.obtener_usuario_por_login(conn, args.usuario)
    if u is None:
        log.error("No existe el usuario %s", args.usuario)
        return EXIT_ERROR
    if not u.telegram_chat_id:
        log.error("El usuario %s no tiene Telegram vinculado", u.usuario)
        return EXIT_ERROR
    texto = f"Mensaje de prueba de DeCA: este chat está vinculado a {u.nombre} ({u.rol})."
    if not telegram.enviar_mensaje(settings, u.telegram_chat_id, texto, parse_mode=""):
        log.error("No se pudo enviar el mensaje de prueba (detalle en el log deca.telegram)")
        return EXIT_ERROR
    log.info("Mensaje de prueba enviado a %s", u.usuario)
    return EXIT_OK


def _version() -> str:
    import deca

    return deca.__version__


def construir_parser() -> argparse.ArgumentParser:
    # Sin Settings(): la ayuda tiene que salir aunque la configuración no sea válida
    p = argparse.ArgumentParser(prog="python -m deca", description="DeCA: documento electrónico de control")
    p.add_argument("--version", action="version", version=f"DeCA {_version()}")
    sub = p.add_subparsers(dest="comando", required=True)

    s = sub.add_parser("estado", help="Versión y estado de la configuración (sin secretos)")
    s.set_defaults(func=_cmd_estado)

    configurar.registrar_parser(sub)

    s = sub.add_parser("serve", help="Arranca la web con uvicorn")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=_puerto, default=8010)
    s.add_argument("--reload", action="store_true", help="Recarga al cambiar el código (solo desarrollo)")
    s.set_defaults(func=_cmd_serve)

    s = sub.add_parser("migrate", help="Crea o actualiza el esquema de la BD")
    s.set_defaults(func=_cmd_migrate)

    s = sub.add_parser("crear-usuario", help="Da de alta un usuario de oficina o conductor")
    s.add_argument("--usuario", required=True)
    s.add_argument("--nombre", help="Nombre visible (por defecto, el usuario)")
    s.add_argument("--rol", required=True, choices=get_args(Rol))
    s.add_argument("--pin", help="PIN de 4 a 12 cifras (si se omite, se pide por teclado)")
    s.set_defaults(func=_cmd_crear_usuario)

    s = sub.add_parser("tarea-diaria",
                       help="Entrega automática a DIAS_ENTREGA_AUTOMATICA días (retira la URL) y purga a "
                            "MESES_RETENCION meses")
    s.add_argument("--una-vez-al-dia", action="store_true",
                   help="No hace nada si ya se hizo hoy (UTC); para planificadores que pueden repetirla")
    s.set_defaults(func=_cmd_tarea_diaria)

    s = sub.add_parser("backup", help="Copia consistente de la BD SQLite")
    s.add_argument("--destino", required=True, help="Carpeta de destino de las copias")
    s.add_argument("--una-vez-al-dia", action="store_true",
                   help="No hace nada si ya se hizo hoy (UTC); para planificadores que pueden repetirla")
    s.set_defaults(func=_cmd_backup)

    s = sub.add_parser("backup-externo",
                       help="Copia completa cifrada (BD + PDF + fotos + terceros) para llevarla fuera de la máquina")
    s.add_argument("--destino", required=True, help="Carpeta de destino de las copias cifradas")
    s.add_argument("--certificado",
                   help="Certificado X.509 (PEM) cuya clave privada descifra (por defecto, BACKUP_EXTERNO_CERTIFICADO; "
                        "sin ninguno de los dos no hace nada)")
    s.add_argument("--una-vez-al-dia", action="store_true",
                   help="No hace nada si ya se hizo hoy (UTC); para planificadores que pueden repetirla")
    s.set_defaults(func=_cmd_backup_externo)

    s = sub.add_parser("republicar",
                       help="Tras restaurar una copia completa: rehace los PDF públicos de los DeCA con URL activa")
    s.set_defaults(func=_cmd_republicar)

    s = sub.add_parser("telegram-webhook", help="Registra el webhook del bot en Telegram (tras cada deploy)")
    s.set_defaults(func=_cmd_telegram_webhook)

    s = sub.add_parser("telegram-cola", help="Envía los avisos pendientes de Telegram (cron cada minuto)")
    s.set_defaults(func=_cmd_telegram_cola)

    s = sub.add_parser("vigilar", help="Avisa por Telegram de fallos (lectura, tareas, copias) y, sin ninguno, "
                                             "manda el latido a HEARTBEAT_URL (cron cada 5 min)")
    s.set_defaults(func=_cmd_vigilar)

    s = sub.add_parser("releer-tercero", help="Vuelve a leer DeCA de terceros desde su copia (no toca el PDF)")
    s.add_argument("--id", type=int, nargs="+", required=True)
    s.add_argument("--usuario", required=True, help="usuario de oficina que queda en la auditoría")
    s.set_defaults(func=_cmd_releer_tercero)

    s = sub.add_parser("telegram-probar", help="Envía un mensaje de prueba al chat vinculado de un usuario")
    s.add_argument("--usuario", required=True)
    s.set_defaults(func=_cmd_telegram_probar)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = construir_parser().parse_args(argv)
    # BD, copias, PDF y fotos: nada legible para otros usuarios de la máquina, venga de cron, sudo o systemd.
    # (Los ficheros que deben leer otros, como la copia pública para nginx, fijan su modo explícitamente.)
    os.umask(0o027)
    try:
        return int(args.func(args))
    except ValidationError as e:
        errores = "; ".join(f"{'.'.join(str(x) for x in err['loc']).upper()}: {err['msg']}" for err in e.errors())
        log.error("Configuración no válida (.env o entorno): %s", errores)
        return EXIT_ERROR
    except UnicodeDecodeError:
        log.error("Configuración no válida: el .env (o el fichero de DECA_CONFIG) no está en UTF-8")
        return EXIT_ERROR
    except EOFError:
        log.error("«%s» pide un dato por teclado y no hay terminal: pásalo como opción (p. ej. --pin)", args.comando)
        return EXIT_ERROR
    except (OSError, sqlite3.Error, DecaError) as e:  # disco, permisos, BD dañada, ficha inexistente: sin traceback
        log.error("No se pudo completar «%s»: %s", args.comando, e)
        return EXIT_ERROR
    except Exception:
        log.exception("Error inesperado en «%s»", args.comando)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

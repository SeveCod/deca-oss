"""Configuración de la app. Todo sale de variables de entorno o de un fichero .env.

Las claves de OpenRouter y el secreto de sesión nunca se escriben en código.
"""

from __future__ import annotations

import os
import re
import secrets
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

PLACEHOLDER = "PENDIENTE"
# Claves publicadas (código y .env.example): con ellas cualquiera firma una cookie de oficina.
CLAVES_DE_EJEMPLO = frozenset({"cambia-esta-clave-en-produccion", "genera-una-clave-larga-y-aleatoria"})



_URL_HTTP = re.compile(r"https?://[^\s/]+(/\S*)?")


def url_http_valida(valor: str) -> bool:
    """``http(s)://host[:puerto][/ruta]`` que se pueda analizar (un puerto no numérico o un IPv6 roto no)."""
    v = valor.strip().rstrip("/")
    if not _URL_HTTP.fullmatch(v):
        return False
    try:
        urlsplit(v).port  # noqa: B018 — el puerto solo se valida al leerlo
    except ValueError:
        return False
    return True


def es_origen(valor: str) -> bool:
    """``BASE_URL``: URL válida sin ruta ni consulta (las rutas de la app viven en la raíz)."""
    v = valor.strip().rstrip("/")
    # Ni ruta, ni consulta, ni fragmento (tampoco vacíos: «https://h?» acabaría en el QR como «https://h?/d/…»)
    return url_http_valida(v) and not any(urlsplit(v)[2:]) and "?" not in v and "#" not in v


def escribir_atomico(destino: Path, datos: bytes, modo: int) -> Path:
    """Escribe ``destino`` de forma atómica: temporal del mismo directorio (nace 0600) → fsync → permisos ``modo`` →
    rename. Nunca queda a medias ni legible para otros mientras se escribe, sea cual sea el umask del proceso, y un
    fallo no deja el temporal."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=destino.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(datos)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, modo)
        os.replace(tmp, destino)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return destino


def escribir_privado(ruta: Path, texto: str) -> None:
    """Fichero de configuración o clave: atómico y 0600."""
    escribir_atomico(ruta, texto.encode("utf-8"), 0o600)


class Settings(BaseSettings):
    """Ajustes de la aplicación; cada campo se puede fijar con la variable de entorno homónima."""

    # hide_input_in_errors: un valor mal puesto puede ser un secreto (token, clave, URL del latido)
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore",
                                      hide_input_in_errors=True)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """``DECA_CONFIG`` apunta a un fichero de configuración adicional, por encima de ``.env`` (el entorno
        del proceso sigue ganando). En Docker vale ``/data/deca.env``: el asistente ``configurar`` escribe
        en el volumen y la configuración sobrevive a reconstruir la imagen."""
        extra = os.environ.get("DECA_CONFIG", "").strip()
        if not extra:
            return init_settings, env_settings, dotenv_settings, file_secret_settings
        adicional = DotEnvSettingsSource(settings_cls, env_file=extra, env_file_encoding="utf-8")
        return init_settings, env_settings, adicional, dotenv_settings, file_secret_settings

    # Nombre de la app en la web (títulos y cabecera)
    app_nombre: str = "DeCA"
    # AGPL-3.0 §13: enlace al código fuente en el pie de todas las páginas. Si modificas la app, pon el de tu copia
    codigo_fuente_url: str = "https://github.com/SeveCod/deca-oss"

    # Rutas y URL pública
    data_dir: Path = Field(default=Path("data"), description="Carpeta de datos: sqlite, pdf, public, fotos")
    base_url: str = Field(default="http://127.0.0.1:8010", description="Origen público sin barra final")
    # IP del proxy inverso cuyas cabeceras X-Forwarded-* se aceptan (uvicorn ``forwarded_allow_ips``; lista
    # separada por comas). Con nginx en la misma máquina, 127.0.0.1; en Docker, la del contenedor del proxy.
    forwarded_allow_ips: str = "127.0.0.1"

    # Seguridad
    secret_key: str = Field(default="cambia-esta-clave-en-produccion", min_length=16)
    sesion_dias: int = Field(7, ge=1)

    # Transportista efectivo (fijo para toda la app)
    empresa_razon_social: str = PLACEHOLDER
    empresa_nif: str = PLACEHOLDER
    empresa_domicilio: str = PLACEHOLDER

    # Extracción con visión vía OpenRouter
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemini-3.6-flash"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_timeout_s: float = Field(60.0, gt=0)
    # Esfuerzo de razonamiento de la lectura de la foto (OpenRouter ``reasoning.effort``; vacío = el del modelo).
    # «minimal»: medido en producción (tanda 2, 20 fotos) ~3,8 s de mediana frente a ~12 s y el mismo acierto. No se
    # envía al modelo de respaldo ni a la lectura del PDF de terceros. Si el proveedor lo rechaza (HTTP 400), la
    # lectura se repite una vez sin él, con el mismo modelo y dentro del plazo (aviso en el log).
    openrouter_reasoning_effort: str = "minimal"
    # Reintento ante un fallo transitorio de la lectura de la foto: modelo de respaldo (vacío = sin reintento).
    # Con respaldo, el intento principal dura como mucho ``openrouter_timeout_principal_s`` y el de respaldo lo
    # que quede de ``openrouter_presupuesto_s``, por debajo del corte de 90 s de nginx (proxy_read_timeout).
    # Sin respaldo, el único intento usa ``openrouter_timeout_s``, también dentro de ``openrouter_presupuesto_s``.
    openrouter_model_respaldo: str = ""
    openrouter_timeout_principal_s: float = Field(30.0, gt=0)
    openrouter_presupuesto_s: float = Field(80.0, gt=0)
    # Lectura del PDF de un DeCA de tercero: solo texto, nunca imágenes
    openrouter_model_texto: str = "google/gemini-3.6-flash"
    importacion_timeout_s: float = Field(15.0, gt=0)
    # Aviso de coherencia en la revisión (services/coherencia.py): peso máximo de CARGA ÚTIL por línea, en kg.
    # Lo fija el propietario; la carga útil de la ficha del vehículo manda si la tiene. Sin ninguno de los dos no
    # se avisa de máximo (sí del mínimo fijo, coherencia.PESO_MIN_KG).
    peso_max_carga_kg: float | None = Field(None, gt=0)
    # Origen, destino y naturaleza: por debajo de esta similitud con todo lo ya usado se avisa «no visto antes»;
    # por encima, se sugiere el valor conocido (un toque, nunca se sustituye solo)
    coherencia_umbral_similitud: float = Field(0.8, ge=0, le=1)
    # Pistas propias de la instalación (formatos de albarán de sus cargadores habituales): se añaden al final del
    # prompt de lectura de la foto. Vacío = solo el prompt genérico.
    extraccion_pistas: str = ""
    # Albaranes cuyo cargador emite su propio DeCA y, si su QR no se lee, vale el albarán en papel: regex (sin
    # distinguir mayúsculas, ``re.search``) contra el nº de albarán leído y el texto de cada QR descifrado de la
    # foto. Con ella no se emite un DeCA nuestro para esa foto ni se pide repetirla. Vacío = la regla no existe.
    albaran_deca_papel_regex: str = ""

    # Bot de Telegram. Sin token o sin secreto el bot queda desactivado: ni red ni webhook.
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_api_base: str = "https://api.telegram.org"
    telegram_timeout_s: float = Field(20.0, gt=0)
    telegram_bot_username: str = ""
    # Grupo de Telegram de oficina (recibe todos los avisos); vacío = solo los usuarios de oficina vinculados
    telegram_oficina_chat_id: str = ""
    # Oficina (grupo y usuarios de oficina) recibe los avisos cuando pasan estos minutos sin avisos nuevos, y
    # entonces la tanda sale ordenada por fecha de transporte (petición de oficina, 2026-11-23). 0 = al instante.
    # Los conductores los reciben siempre al instante.
    telegram_oficina_espera_min: int = Field(2, ge=0)
    # Teléfono de oficina para el botón «Llamar» cuando un DeCA de tercero tiene un problema
    oficina_telefono: str = ""

    # Latido para un monitor externo (dead-man switch: healthchecks.io, Uptime Kuma «push»…): ``vigilar`` le hace
    # un GET cada 5 min si no hay ningún problema. Si las tareas se paran o algo falla, el latido falta y el monitor
    # avisa, también sin Telegram. Vacío = sin latido. Lleva un token: no se escribe en los logs.
    heartbeat_url: str = ""
    # /healthz de la propia app, que ``vigilar`` consulta cada 5 min: si no da 200, avisa y corta el latido (así un
    # solo control externo, el de HEARTBEAT_URL, cubre la app y las tareas). En Docker, el servicio ``tareas`` lo
    # fija en http://app:8010/healthz. Vacío = no se comprueba.
    app_healthz_url: str = "http://127.0.0.1:8010/healthz"
    # Certificado X.509 público (PEM) de la copia completa cifrada diaria (``backup-externo``: BD + PDF + fotos +
    # terceros). Vacío = solo la copia de la BD. Con él, ``vigilar`` avisa si la copia completa no se hace.
    backup_externo_certificado: str = ""

    # Exportación de viajes para un sistema de gestión externo (TMS): GET /api/viajes, contrato deca-portes/1.
    # Vacío = endpoint 404.
    deca_export_token: str = ""

    # Retención (Resolución 3º.5 y Orden art. 9)
    # Días tras la creación del DeCA (o su fecha de transporte, si es posterior) para darlo por entregado
    # y retirar su URL pública
    # Suelos legales: URL activa al menos 7 días (3º.5) y conservación de un año (art. 9). Un valor menor, o 0,
    # haría que la tarea diaria retire o purgue antes de plazo.
    dias_entrega_automatica: int = Field(10, ge=7)
    meses_retencion: int = Field(13, ge=12)
    # Recogida temporal de fotos originales de la subida web para medir cuánto se puede reducirlas en el móvil
    # (0 = apagado). Con N > 0 guarda las primeras hasta que haya N a la vez; se purgan a los 14 días.
    originales_max: int = Field(0, ge=0)

    # Zona horaria de presentación
    zona_horaria: str = "Europe/Madrid"

    @field_validator("telegram_webhook_secret", "deca_export_token")
    @classmethod
    def _secreto_largo(cls, v: str) -> str:
        """Vacío = función apagada; si se pone, 32 caracteres o más: el webhook y la exportación se protegen solo
        con este secreto y uno corto se adivina (genera uno con ``openssl rand -hex 32``)."""
        if v.strip() and len(v.strip()) < 32:
            raise ValueError("tiene que tener 32 caracteres o más (genera uno con `openssl rand -hex 32`)")
        return v

    @field_validator("telegram_webhook_secret")
    @classmethod
    def _secreto_juego_telegram(cls, v: str) -> str:
        """Telegram solo acepta A-Z, a-z, 0-9, «_» y «-» (hasta 256) en ``secret_token``: con otro carácter
        ``setWebhook`` falla y el webhook nunca casa."""
        if v.strip() and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", v.strip()):
            raise ValueError("solo letras sin tilde, cifras, «_» y «-» (genera uno con `openssl rand -hex 32`)")
        return v

    @field_validator("base_url", "openrouter_base_url", "telegram_api_base", "codigo_fuente_url")
    @classmethod
    def _url_valida(cls, v: str) -> str:
        """Una URL mala fallaba tarde: la pública queda impresa en el QR de PDF ya emitidos (no se editan)."""
        if not url_http_valida(v):
            raise ValueError(f"tiene que ser una URL que empiece por https:// (o http:// en local): «{v}»")
        return v

    @field_validator("heartbeat_url", "app_healthz_url")
    @classmethod
    def _latido_valido(cls, v: str) -> str:
        """Vacío = sin latido. Una URL mala fallaría en silencio cada 5 min: falla al arrancar. El error no la
        repite (lleva el token del monitor)."""
        if v.strip() and not url_http_valida(v.strip()):
            raise ValueError("tiene que ser una URL que empiece por https:// (o http:// en local)")
        return v.strip()

    @field_validator("base_url")
    @classmethod
    def _base_url_es_origen(cls, v: str) -> str:
        if not es_origen(v):
            raise ValueError(f"tiene que ser solo el origen, sin ruta (https://deca.example.com): «{v}»")
        return v

    @field_validator("zona_horaria")
    @classmethod
    def _zona_valida(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"zona horaria desconocida: «{v}» (p. ej. Europe/Madrid)") from None
        return v

    @field_validator("peso_max_carga_kg", mode="before")
    @classmethod
    def _vacio_es_none(cls, v: object) -> object:
        """``PESO_MAX_CARGA_KG=`` en el .env equivale a no definirla (sin aviso de máximo)."""
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("albaran_deca_papel_regex")
    @classmethod
    def _regex_valido(cls, v: str) -> str:
        """Un patrón mal escrito falla al arrancar, no al subir la primera foto."""
        if v.strip():
            try:
                re.compile(v)
            except re.error as e:
                raise ValueError(f"ALBARAN_DECA_PAPEL_REGEX no es una regex válida: {e}") from e
        return v

    @property
    def deca_papel(self) -> re.Pattern[str] | None:
        """``albaran_deca_papel_regex`` compilado; None si está vacío (un patrón vacío casaría con todo)."""
        return re.compile(self.albaran_deca_papel_regex, re.IGNORECASE) if self.albaran_deca_papel_regex.strip() \
            else None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "deca.sqlite"

    @property
    def pdf_dir(self) -> Path:
        return self.data_dir / "pdf"

    @property
    def public_dir(self) -> Path:
        return self.data_dir / "public"

    @property
    def fotos_dir(self) -> Path:
        return self.data_dir / "fotos"

    @property
    def rechazadas_dir(self) -> Path:
        """Fotos rechazadas por QR ilegible, solo para diagnóstico; se purgan a los 14 días."""
        return self.data_dir / "rechazadas"

    @property
    def originales_dir(self) -> Path:
        """Fotos tal como las sube el móvil (sin reducir), solo para medir; se purgan a los 14 días."""
        return self.data_dir / "originales"

    @property
    def terceros_dir(self) -> Path:
        """Copias de los DeCA emitidos por terceros; nunca se sirven en público."""
        return self.data_dir / "terceros"

    @property
    def destinos_sugeridos_path(self) -> Path:
        """Lista fija de destinos para el autocompletado (CSV exportado del sistema de gestión). Fuera de git:
        lleva nombres de personas físicas. Si no existe, solo se sugieren los destinos ya usados."""
        return self.data_dir / "destinos_sugeridos.csv"

    @property
    def telegram_activo(self) -> bool:
        """El bot solo funciona con token y secreto del webhook."""
        return bool(self.telegram_bot_token.strip() and self.telegram_webhook_secret.strip())

    @property
    def canales_de_alerta(self) -> list[str]:
        """Por dónde salen de la máquina las alertas de ``vigilar``. Vacía: solo quedan en el log."""
        return [nombre for nombre, activo in (("telegram", self.telegram_activo), ("latido", bool(self.heartbeat_url)))
                if activo]

    @property
    def empresa_completa(self) -> bool:
        """False mientras razón social, NIF o domicilio del transportista sigan en placeholder."""
        return PLACEHOLDER not in (self.empresa_razon_social, self.empresa_nif, self.empresa_domicilio)

    def asegurar_clave(self) -> None:
        """Sin ``SECRET_KEY`` propia (la de ejemplo es pública) usa una aleatoria guardada en
        ``data_dir/secret_key`` (0600): se genera en el primer arranque y se reutiliza en los siguientes.
        Si el fichero está vacío o es corto (corte al escribirlo), se regenera: nunca se firma con él."""
        if self.secret_key not in CLAVES_DE_EJEMPLO:
            return
        fichero = self.data_dir / "secret_key"
        clave = fichero.read_text(encoding="utf-8").strip() if fichero.exists() else ""
        if len(clave) < 32:
            clave = secrets.token_hex(32)
            escribir_privado(fichero, clave)
        self.secret_key = clave

    def preparar_directorios(self) -> None:
        for d in (self.data_dir, self.pdf_dir, self.public_dir, self.fotos_dir, self.terceros_dir):
            d.mkdir(parents=True, exist_ok=True)

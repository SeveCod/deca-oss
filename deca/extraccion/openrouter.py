"""Llamadas a OpenRouter: campos del art. 6 de la foto de un albarán (visión) y del texto del PDF de un
DeCA emitido por un tercero (solo texto).

Privacidad: `provider.zdr = true` (solo proveedores sin retención). Nunca se loguea la imagen ni la clave.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from deca.config import Settings
from deca.extraccion.esquema import (
    CAMPOS,
    CAMPOS_ENVIO_TERCERO,
    CAMPOS_TERCERO,
    CONFIANZAS,
    FALTA_CLAVE,
    JSON_SCHEMA,
    JSON_SCHEMA_TERCERO,
    CampoExtraido,
    ExtraccionResult,
    LecturaTercero,
)

logger = logging.getLogger("deca.extraccion")

SYSTEM_PROMPT = """Eres un lector de documentación portuaria de transporte de mercancías por carretera \
(albaranes, órdenes de transporte, notas de entrega o de carga emitidas en un puerto).
Tu tarea es leer la foto y devolver SOLO los campos del esquema JSON, sin texto adicional.

Qué es cada campo:
- origen: lugar de carga de la mercancía (puerto, terminal, muelle, almacén o dirección de recogida). \
Si el documento indica el almacén de carga con un código (p. ej. una columna "ALM" con 1 o 2) y en otra parte \
del documento, a menudo en la letra pequeña del pie, explica a qué dirección corresponde cada código, \
devuelve el código con SU dirección (p. ej. "ALM 2, calle K, polígono industrial"), no la dirección del \
membrete del emisor.
- destino: lugar de entrega de la mercancía (dirección, población, empresa o almacén de descarga). Si el \
destino es el domicilio del cliente o receptor, devuelve su nombre seguido del domicilio (p. ej. \
"GANADERIA X, S.C., Lugar Y 13 - Parroquia - Municipio"), no solo la dirección.
- naturaleza: nombre genérico del producto transportado, breve y sin códigos de artículo, lotes ni \
calidades comerciales (p. ej. "harina de soja", "salvado de trigo", "bobinas de acero").
- peso_kg: peso de la mercancía en kilogramos, como número escrito sin unidades ni separadores de miles. \
Si el documento dice "12.500", "12500 kg" o "12,5 t", devuelve "12500".
- numero_albaran: número del albarán, ticket de báscula o documento de carga, tal cual aparece escrito \
(p. ej. "ABC-00012345"). Si no hay un número de documento claro, null.
- hora_carga: hora a la que se carga el camión, en formato HH:MM (24 h). Si el albarán trae hora de entrada \
y de salida (p. ej. «HORA ENT.» y «HORA SAL.»), la de entrada. Si no hay ninguna hora de \
carga clara, null; no uses la hora de impresión del documento.
- cargador_texto: nombre de la empresa cargadora (quien contrata el transporte) tal cual aparece escrito, \
SIN NIF/CIF ni dirección.
- fecha: fecha del transporte o de la carga en formato AAAA-MM-DD.
- tiene_qr: true si en el documento se ve algún código QR (un cuadrado de puntos en blanco y negro, grande o \
pequeño, nítido o borroso); false si no hay ninguno. No es un campo con confianza: solo true o false.
- tiene_qr_deca: true solo si ves un código QR con el rótulo «DeCA» o «QR DeCA» junto a él (el del DeCA del \
cargador suele ser pequeño; si el albarán lleva otro QR sin ese rótulo, ese NO lo es). Cualquier otro QR \
(sin ese rótulo) no cuenta: false. Solo true o false.
- notas: una frase breve si hay algo relevante para la persona que revisa (p. ej. varias partidas, texto \
ilegible); si no, null.

Reglas:
- Cada campo es un objeto {"valor": ..., "confianza": "alta" | "media" | "baja"}.
- Si un dato no aparece o tienes cualquier duda, pon "valor": null y "confianza": "baja".
- No inventes ni deduzcas datos que no estén escritos en el documento.
- Usa "alta" solo si el dato se lee con claridad y sin ambigüedad sobre qué campo es."""

USER_TEXT = "Lee este documento de transporte y devuelve los campos del esquema."


def system_prompt(settings: Settings) -> str:
    """El prompt genérico más ``Settings.extraccion_pistas`` (formatos propios de la instalación), si hay."""
    pistas = settings.extraccion_pistas.strip()
    return f"{SYSTEM_PROMPT}\n\nPistas de esta instalación:\n{pistas}" if pistas else SYSTEM_PROMPT

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)
_PESO = re.compile(r"^([\d.,]+)\s*([a-zñ.]*)$")
_MILES_PUNTO = re.compile(r"^\d{1,3}(\.\d{3})+$")
_UNIDADES: dict[str, int] = {
    "": 1, "kg": 1, "kgs": 1, "kilo": 1, "kilos": 1, "kilogramo": 1, "kilogramos": 1,
    "t": 1000, "tm": 1000, "tn": 1000, "ton": 1000, "tons": 1000, "tonelada": 1000, "toneladas": 1000,
}


def normalizar_peso(texto: str) -> str | None:
    """Convierte un peso escrito a kg como número en texto ("12,5 t" → "12500"); None si no es válido.

    Convención española: la coma es decimal; el punto es de miles solo con grupos de tres cifras.
    """
    m = _PESO.match(texto.strip().lower())
    if not m:
        return None
    numero, unidad = m.group(1), m.group(2).rstrip(".")
    if unidad not in _UNIDADES:
        return None
    try:
        if "," in numero:
            entero, _, decimal = numero.partition(",")
            valor = Decimal(f"{entero.replace('.', '')}.{decimal}")
        elif _MILES_PUNTO.match(numero):
            valor = Decimal(numero.replace(".", ""))
        else:
            valor = Decimal(numero)
    except InvalidOperation:
        return None
    kg = valor * _UNIDADES[unidad]
    if kg <= 0:
        return None
    if kg == kg.to_integral_value():
        try:
            return str(int(kg))
        except ValueError:  # más de 4300 cifras: basura del modelo, no un peso
            return None
    return format(kg.normalize(), "f")


def _limpiar_fences(contenido: str) -> str:
    m = _FENCE.match(contenido)
    return m.group(1) if m else contenido.strip()


def _texto(valor: Any) -> str | None:
    return valor.strip() or None if isinstance(valor, str) else None


def _campo(bruto: Any) -> CampoExtraido:
    """Convierte lo que devuelva el modelo en un CampoExtraido, degradando sin reventar."""
    if not isinstance(bruto, dict):
        return CampoExtraido(valor=None, confianza="baja")
    valor = _texto(bruto.get("valor"))
    confianza = bruto.get("confianza")
    if valor is None or confianza not in CONFIANZAS:
        confianza = "baja"
    return CampoExtraido(valor=valor, confianza=confianza)


def _parsear(datos: dict[str, Any], modelo: str) -> ExtraccionResult:
    campos = {c: _campo(datos.get(c)) for c in CAMPOS}
    peso = campos["peso_kg"]
    if peso.valor is not None:
        normalizado = normalizar_peso(peso.valor)
        campos["peso_kg"] = (
            CampoExtraido(valor=normalizado, confianza=peso.confianza)
            if normalizado is not None
            else CampoExtraido(valor=None, confianza="baja")
        )
    hora = campos["hora_carga"]
    if hora.valor is not None and hora.confianza != "baja":
        # Las horas impresas son cifras diminutas y el modelo las confunde con aplomo (15:33 → 18:38, «alta»,
        # medido 2026-10-15): solo se ofrece como sugerencia a revisar, nunca como lectura fiable
        campos["hora_carga"] = CampoExtraido(valor=hora.valor, confianza="baja")
    return ExtraccionResult(**campos, tiene_qr=datos.get("tiene_qr") is True,
                            tiene_qr_deca=datos.get("tiene_qr_deca") is True, notas=_texto(datos.get("notas")),
                            modelo=modelo)


def _armazon(
    modelo: str, nombre: str, schema: dict[str, Any], max_tokens: int, mensajes: list[dict[str, Any]]
) -> dict[str, Any]:
    """Cuerpo común de ``/chat/completions``. ``provider.zdr`` va siempre: solo proveedores sin retención."""
    return {
        "model": modelo,
        "temperature": 0,
        "max_tokens": max_tokens,
        "provider": {"zdr": True},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": nombre, "strict": True, "schema": schema},
        },
        "messages": mensajes,
    }


MAX_TOKENS_LECTURA = 6000


def _body(imagen_jpeg: bytes, modelo: str, effort: str, prompt: str) -> dict[str, Any]:
    imagen_b64 = base64.b64encode(imagen_jpeg).decode("ascii")
    # Los Gemini 3.x razonan (~1500 tokens con un albarán) y ese gasto sale del mismo límite: con 800 el JSON
    # llegaba cortado ("respuesta no válida"). Solo se factura lo usado. Con ``effort`` (``minimal`` desde la
    # tanda 2 de producción) el razonamiento queda en 0 tokens: ~3,8 s frente a ~12 s, mismo acierto.
    body = _armazon(modelo, "deca_extraccion", JSON_SCHEMA, MAX_TOKENS_LECTURA, [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": USER_TEXT},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{imagen_b64}"}},
            ],
        },
    ])
    if effort:
        body["reasoning"] = {"effort": effort}
    return body


def _cortada(cuerpo: Any) -> bool:
    """El modelo se quedó sin ``max_tokens`` (los que razonan gastan parte del límite antes del JSON)."""
    try:
        return bool(cuerpo["choices"][0]["finish_reason"] == "length")
    except (KeyError, IndexError, TypeError):
        return False


@dataclass(frozen=True)
class _Fallo:
    """Error de una llamada: texto para el usuario, si merece un reintento (transitorio) y el HTTP si lo hubo."""

    mensaje: str
    reintentable: bool
    status: int | None = None


MIN_REINTENTO_S = 5.0  # con menos margen dentro del presupuesto, el reintento no llegaría a tiempo


def _ahora() -> float:
    """Reloj del plazo de lectura (monotónico; los tests lo sustituyen)."""
    return time.monotonic()


def plazo_lectura(settings: Settings) -> float:
    """Plazo límite para leer las fotos de una petición: ``openrouter_presupuesto_s`` desde ahora. Se fija al
    recibir la foto, antes del QR, para que lo que tarde zxing se descuente (nginx corta la petición entera)."""
    return _ahora() + settings.openrouter_presupuesto_s


def _completar(
    body: dict[str, Any], settings: Settings, client: httpx.Client | None, timeout_s: float
) -> dict[str, Any] | _Fallo:
    """POST a ``/chat/completions`` y JSON del mensaje del modelo, o el fallo.

    Nunca lanza por errores de red, HTTP o JSON. Transitorios (reintentables): timeout, conexión,
    HTTP 429 y 5xx, respuesta cortada o JSON inválido. Un 4xx de la petición no se reintenta.
    """
    modelo = body["model"]
    url = f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "HTTP-Referer": settings.base_url,
        "X-Title": "DeCA",
    }
    propio = client is None
    http = client or httpx.Client(timeout=timeout_s)
    inicio = time.monotonic()
    try:
        respuesta = http.post(url, headers=headers, json=body, timeout=timeout_s)
    except httpx.TimeoutException:
        logger.warning("OpenRouter: tiempo agotado (%.0f s, modelo %s)", timeout_s, modelo)
        return _Fallo("Tiempo de espera agotado al leer la foto", reintentable=True)
    except httpx.HTTPError as exc:
        logger.warning("OpenRouter: error de conexión (%s, modelo %s)", type(exc).__name__, modelo)
        return _Fallo("No se pudo conectar con el servicio de lectura", reintentable=True)
    finally:
        if propio:
            http.close()
    ms = int((time.monotonic() - inicio) * 1000)

    if respuesta.status_code != 200:
        logger.warning("OpenRouter: HTTP %s en %d ms (modelo %s)", respuesta.status_code, ms, modelo)
        return _Fallo(f"El servicio de lectura respondió HTTP {respuesta.status_code}",
                      reintentable=respuesta.status_code == 429 or respuesta.status_code >= 500,
                      status=respuesta.status_code)

    cuerpo: Any = None
    try:
        cuerpo = respuesta.json()
        contenido = cuerpo["choices"][0]["message"]["content"]
        datos = json.loads(_limpiar_fences(contenido))
        if not isinstance(datos, dict):
            raise TypeError("el JSON no es un objeto")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        if _cortada(cuerpo):
            logger.warning("OpenRouter: respuesta cortada por max_tokens en %d ms (modelo %s, uso %s)",
                           ms, modelo, cuerpo.get("usage"))
            return _Fallo("Respuesta del modelo cortada por el límite de tokens", reintentable=True)
        logger.warning("OpenRouter: respuesta no válida en %d ms (modelo %s): %s", ms, modelo, type(exc).__name__)
        return _Fallo("Respuesta del modelo no válida", reintentable=True)

    uso = cuerpo.get("usage") if isinstance(cuerpo, dict) else None
    tokens = uso.get("total_tokens") if isinstance(uso, dict) else None
    logger.info("OpenRouter: modelo=%s ms=%d tokens=%s", modelo, ms, tokens)
    return datos


def extraer_campos(
    imagen_jpeg: bytes, settings: Settings, client: httpx.Client | None = None, plazo: float | None = None,
) -> ExtraccionResult:
    """Envía la foto (ya preparada como JPEG) a OpenRouter y devuelve los campos leídos.

    Ante un fallo transitorio, un solo reintento con otro modelo; reparto del tiempo en
    ``Settings.openrouter_model_respaldo``, contado hasta ``plazo`` (``plazo_lectura``; sin él, desde ahora).
    Sin tiempo restante no se llama. Nunca lanza por errores de red, HTTP o JSON:
    devuelve `ExtraccionResult.vacio(error=...)`.
    """
    modelo = settings.openrouter_model
    if not settings.openrouter_api_key:
        logger.warning("Extracción omitida: falta OPENROUTER_API_KEY")
        return ExtraccionResult.vacio(error=FALTA_CLAVE, modelo=modelo)
    if plazo is None:
        plazo = plazo_lectura(settings)
    respaldo = settings.openrouter_model_respaldo
    tope = settings.openrouter_timeout_principal_s if respaldo else settings.openrouter_timeout_s
    timeout = min(tope, plazo - _ahora())
    if timeout <= 0:
        logger.warning("OpenRouter: sin tiempo para leer la foto (plazo agotado antes de llamar, modelo %s)", modelo)
        return ExtraccionResult.vacio(error="Tiempo de espera agotado al leer la foto", modelo=modelo)
    # La imagen se codifica una vez
    body = _body(imagen_jpeg, modelo, settings.openrouter_reasoning_effort, system_prompt(settings))
    datos = _completar(body, settings, client, timeout)
    sin_reasoning = {k: v for k, v in body.items() if k != "reasoning"}
    fallos: list[_Fallo] = []  # los de cada intento, solo para el resumen del log
    reintentos: list[str] = []
    if isinstance(datos, _Fallo) and datos.status == 400 and "reasoning" in body:
        # Salvaguarda del ``effort``: si el proveedor lo rechaza, una vez más con el mismo modelo y sin él
        restante = min(tope, plazo - _ahora())
        if restante > 0:
            logger.warning("OpenRouter rechazó reasoning.effort=%s; leído sin él (modelo %s)",
                           settings.openrouter_reasoning_effort, modelo)
            fallos.append(datos)
            reintentos.append("sin_effort")
            datos = _completar(sin_reasoning, settings, client, restante)
    if isinstance(datos, _Fallo) and datos.reintentable and respaldo:
        restante = plazo - _ahora()
        if restante >= MIN_REINTENTO_S:
            logger.info("OpenRouter: reintento con %s (%.0f s de margen) tras: %s", respaldo, restante, datos.mensaje)
            fallos.append(datos)
            reintentos.append("respaldo")
            modelo = respaldo
            # Mismo cuerpo con el modelo de respaldo y sin ``effort``: otro proveedor puede no admitirlo
            datos = _completar(sin_reasoning | {"model": modelo}, settings, client, restante)
    if isinstance(datos, _Fallo):
        fallos.append(datos)
        resultado = ExtraccionResult.vacio(error=datos.mensaje, modelo=modelo)
    else:
        resultado = _parsear(datos, modelo)
        if "respaldo" in reintentos:
            resultado = _de_respaldo(resultado)
    # Una línea por lectura, sin datos del albarán: qué modelo leyó, si hubo 429 y qué reintentos se hicieron
    logger.info("Lectura de foto: modelo=%s respaldo=%s http_429=%s reintentos=%s resultado=%s",
                modelo, "sí" if resultado.respaldo else "no",
                "sí" if any(f.status == 429 for f in fallos) else "no",
                ",".join(reintentos) or "ninguno", resultado.error or "ok")
    return resultado


def _de_respaldo(res: ExtraccionResult) -> ExtraccionResult:
    """Lectura del modelo de respaldo (acierta menos que el principal):
    todos los campos a confianza «baja», diga lo que diga el modelo, y marcada para que la revisión lo avise."""
    bajas = {c: CampoExtraido(valor=getattr(res, c).valor, confianza="baja") for c in CAMPOS}
    return res.model_copy(update={**bajas, "respaldo": True})


# ---------------------------------------------------------------- DeCA de terceros

MAX_CARACTERES_TEXTO = 20_000  # un DeCA ocupa una o dos páginas: lo demás sobra

SYSTEM_PROMPT_TERCERO = """Eres un lector de documentos de control administrativo del transporte de \
mercancías por carretera (DeCA, art. 6 de la Orden FOM/2861/2012) emitidos por consignatarios o cargadores.
Recibes el TEXTO extraído de su PDF. Devuelve SOLO los campos del esquema JSON, sin texto adicional.

- cargador_*: cargador contractual (nombre o razón social, NIF, domicilio).
- transportista_*: transportista efectivo (nombre o razón social, NIF).
- envios: un elemento por envío con origen (lugar de carga), destino (lugar de entrega), naturaleza de la \
mercancía, peso_o_magnitud tal cual aparece (p. ej. "24.500 kg") y numero_albaran: el número de albarán \
al que corresponde, tal cual aparece (p. ej. "ABC/123456").
- autorizacion_especial: solo si el documento menciona una autorización especial de circulación.
- fecha_transporte: fecha del transporte en formato AAAA-MM-DD.
- matricula_tractora y matricula_semirremolque: matrículas del vehículo tal cual aparecen.
- observaciones: texto de observaciones si lo hay.

Reglas: si un dato no aparece, devuelve null. No infieras ni inventes nada, y menos un NIF: copia \
exactamente lo que está escrito o null."""


def _body_texto(texto: str, modelo: str) -> dict[str, Any]:
    return _armazon(modelo, "deca_tercero", JSON_SCHEMA_TERCERO, MAX_TOKENS_LECTURA, [
        {"role": "system", "content": SYSTEM_PROMPT_TERCERO},
        {"role": "user", "content": texto[:MAX_CARACTERES_TEXTO]},
    ])


def leer_deca_tercero(texto: str, settings: Settings) -> LecturaTercero:
    """Datos del art. 6 del texto de un DeCA ajeno. Nunca lanza: sin clave o ante error, todo a null y
    ``error`` con el motivo."""
    modelo = settings.openrouter_model_texto
    if not settings.openrouter_api_key:
        logger.warning("Lectura del DeCA de tercero omitida: falta OPENROUTER_API_KEY")
        return LecturaTercero(error=FALTA_CLAVE, modelo=modelo)
    datos = _completar(_body_texto(texto, modelo), settings, None, settings.openrouter_timeout_s)
    if isinstance(datos, _Fallo):
        return LecturaTercero(error=datos.mensaje, modelo=modelo)
    envios = datos.get("envios")
    return LecturaTercero(
        **{c: _texto(datos.get(c)) for c in CAMPOS_TERCERO},
        envios=[{c: _texto(e.get(c)) for c in CAMPOS_ENVIO_TERCERO}
                for e in (envios if isinstance(envios, list) else []) if isinstance(e, dict)],
        modelo=modelo,
    )

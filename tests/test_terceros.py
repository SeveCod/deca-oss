"""DeCA de terceros y cola de Telegram. Importación (HTTPS, SSRF, HTML, duplicados, avisos),
validación determinista, cola con reintentos, bot (enlace, foto del QR, PDF), web (API del escáner,
detalle, QR original, asignación), purga a 13 meses y migración v4 → v5. Toda la red la intercepta
respx y la resolución DNS se sustituye (``terceros._direcciones``)."""

from __future__ import annotations

import io
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from conftest import NIF_TRANSPORTISTA, REGEX_DECA_PAPEL, sin_v6, sobre_openrouter
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from deca.config import Settings
from deca.db import MIGRACIONES, SCHEMA_PATH, VERSION_ESQUEMA, connect, migrate
from deca.extraccion import LecturaTercero, openrouter, qr_lector
from deca.extraccion.pdf_texto import TextoPdf
from deca.models import Cargador, Deca, DecaForm, Usuario, Vehiculo
from deca.services import captura, decas, fichas, notificaciones, qr, tareas, telegram, terceros, validacion_terceros
from deca.tiempo import a_madrid, ahora_utc, iso_utc

TOKEN = "123456:TOKEN-de-pruebas"
SECRETO = "secreto-del-webhook-de-pruebas-0123456789"
API = f"https://api.telegram.org/bot{TOKEN}"
FICHEROS = f"https://api.telegram.org/file/bot{TOKEN}"
URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"
URL_DECA = "https://graneles.test/deca/abc123.pdf"
CHAT_LUCIA = "2001"
CHAT_OFICINA = "1001"
GRUPO_OFICINA = "-100777"
_DNS = {"graneles.test": ["93.184.216.34"], "otro.test": ["93.184.216.35"], "interno.test": ["10.0.0.5"],
        "local.test": ["127.0.0.1"], "v6.test": ["::1"]}


@pytest.fixture
def settings(settings: Settings, request: pytest.FixtureRequest) -> Settings:
    """Con ``@pytest.mark.deca_papel``, la regla «el cargador emite su DeCA y vale el papel» encendida."""
    regex = REGEX_DECA_PAPEL if request.node.get_closest_marker("deca_papel") else ""
    return settings.model_copy(update={
        "telegram_bot_token": TOKEN, "telegram_webhook_secret": SECRETO, "telegram_oficina_chat_id": GRUPO_OFICINA,
        "openrouter_api_key": "sk-or-prueba", "openrouter_base_url": "https://openrouter.test/api/v1",
        "oficina_telefono": "+34986000000", "albaran_deca_papel_regex": regex,
    })


@pytest.fixture(autouse=True)
def dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terceros, "_direcciones", lambda host: _DNS.get(host, ["93.184.216.40"]))


@pytest.fixture
def oficina(conn: sqlite3.Connection) -> Usuario:
    u = fichas.crear_usuario(conn, nombre="Oficina Ejemplo", usuario="oficina", pin="1234", rol="oficina")
    return fichas.vincular_telegram(conn, u.id, CHAT_OFICINA)


@pytest.fixture
def flota(conn: sqlite3.Connection, vehiculo: Vehiculo) -> list[Vehiculo]:
    return [vehiculo, fichas.crear_vehiculo(conn, matricula="R-9876-BCD", tipo="semirremolque"),
            fichas.crear_vehiculo(conn, matricula="5678 XYZ", tipo="tractora")]


@pytest.fixture
def lucia(conn: sqlite3.Connection, flota: list[Vehiculo]) -> Usuario:
    u = fichas.crear_usuario(conn, nombre="Lucía Ejemplo", usuario="lucia", pin="5678", rol="conductor")
    conn.execute("UPDATE usuarios SET vehiculo_habitual_id = ? WHERE id = ?", (flota[0].id, u.id))
    return fichas.vincular_telegram(conn, u.id, CHAT_LUCIA)


def _hoy(settings: Settings) -> date:
    return a_madrid(ahora_utc(), settings.zona_horaria).date()


def _lectura(settings: Settings, **cambios: Any) -> dict[str, Any]:
    datos: dict[str, Any] = {
        "cargador_nombre": "Graneles Ejemplo S.L.", "cargador_nif": "B00000001",
        "cargador_domicilio": "Muelle de Bouzas, Vigo",
        "transportista_nombre": "Transportes Ejemplo S.L.", "transportista_nif": NIF_TRANSPORTISTA,
        "envios": [{"origen": "Terminal de Bouzas", "destino": "Polígono A Granxa", "naturaleza": "Contenedor 40'",
                    "peso_o_magnitud": "24.500 kg"}],
        "autorizacion_especial": None, "fecha_transporte": _hoy(settings).isoformat(),
        "matricula_tractora": "1234 KLM", "matricula_semirremolque": "R-9876-BCD", "observaciones": None,
    }
    datos.update(cambios)
    return datos


def _modelo(datos: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=sobre_openrouter(datos))


# Texto del PDF simulado: incluye el NIF y las matrículas que «lee» el modelo de ``_lectura``.
TEXTO_PDF = f"DOCUMENTO DE CONTROL Graneles Ejemplo {NIF_TRANSPORTISTA} 1234 KLM R-9876-BCD"


def pdf_tercero(texto: str = TEXTO_PDF, qr_url: str | None = None,
                relleno: int = 0) -> bytes:
    """PDF nativo con texto (y opcionalmente el QR como imagen y relleno para engordarlo)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)  # misma fecha e ID en cada llamada: mismo hash
    c.drawString(72, 750, texto)
    if qr_url:
        c.drawImage(ImageReader(io.BytesIO(qr.qr_png(qr_url))), 72, 500, 150, 150)
    c.save()
    return buf.getvalue() + (b"%" + b"x" * relleno + b"\n" if relleno else b"")


def pdf_escaneado() -> bytes:
    """Solo una imagen, sin texto seleccionable."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, invariant=1)  # misma fecha e ID en cada llamada: mismo hash
    img = Image.new("RGB", (200, 100), (240, 240, 240))
    png = io.BytesIO()
    img.save(png, format="PNG")
    c.drawImage(ImageReader(io.BytesIO(png.getvalue())), 72, 600, 200, 100)
    c.save()
    return buf.getvalue()


class Red:
    """Servidor del tercero, OpenRouter y Bot API simulados."""

    def __init__(self, mock: respx.MockRouter, settings: Settings) -> None:
        self.mock = mock
        self.deca = mock.get(URL_DECA).respond(200, content=pdf_tercero(),
                                               headers={"content-type": "application/pdf"})
        self.openrouter = mock.post(URL_OPENROUTER)
        self.openrouter.return_value = _modelo(_lectura(settings))
        self.archivos: dict[str, bytes] = {}
        for metodo in ("sendDocument", "sendPhoto", "sendMessage"):
            mock.post(f"{API}/{metodo}", name=metodo).respond(json={"ok": True, "result": {}})
        mock.post(f"{API}/getFile").mock(side_effect=self._get_file)
        mock.get(url__startswith=f"{FICHEROS}/").mock(side_effect=self._descargar)

    def _get_file(self, request: httpx.Request) -> httpx.Response:
        file_id = parse_qs(request.content.decode())["file_id"][0]
        return httpx.Response(200, json={"ok": True, "result": {
            "file_id": file_id, "file_size": len(self.archivos[file_id]), "file_path": f"docs/{file_id}"}})

    def _descargar(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=self.archivos[request.url.path.rsplit("/", 1)[-1]])

    def chats(self, metodo: str) -> list[str]:
        return [_campo(c.request, "chat_id") or "" for c in self.mock.routes[metodo].calls]

    def textos(self) -> list[str]:
        return [parse_qs(c.request.content.decode())["text"][0] for c in self.mock.routes["sendMessage"].calls]


@pytest.fixture
def red(settings: Settings) -> Iterator[Red]:
    with respx.mock(assert_all_called=False) as mock:
        yield Red(mock, settings)


def _campo(peticion: httpx.Request, nombre: str) -> str | None:
    cuerpo = peticion.content.decode("latin-1")
    m = re.search(rf'name="{nombre}"\r\n\r\n(.*?)\r\n--', cuerpo, re.DOTALL)
    if m:
        return m.group(1).encode("latin-1").decode("utf-8")
    valores = parse_qs(peticion.content.decode("utf-8")).get(nombre)
    return valores[0] if valores else None


def _pendientes(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM notificaciones ORDER BY id").fetchall()


# ---------------------------------------------------------------- descarga e importación


@pytest.mark.parametrize("url, motivo", [
    ("http://graneles.test/deca.pdf", "https"),
    ("https://interno.test/deca.pdf", "red privada"),
    ("https://local.test/deca.pdf", "red privada"),
    ("https://v6.test/deca.pdf", "red privada"),
    ("ftp://graneles.test/deca.pdf", "https"),
])
def test_url_rechazada_sin_descargar(url: str, motivo: str) -> None:
    with respx.mock(assert_all_called=False) as mock:
        ruta = mock.route().respond(200, content=pdf_tercero())
        with pytest.raises(terceros.DescargaFallida, match=motivo):
            terceros.comprobar_url(url)
        assert ruta.call_count == 0


def test_redireccion_a_red_privada_se_rechaza(settings: Settings) -> None:
    with respx.mock() as mock:
        mock.get(URL_DECA).respond(302, headers={"location": "https://interno.test/x.pdf"})
        with pytest.raises(terceros.DescargaFallida, match="red privada"):
            terceros.descargar_pdf(URL_DECA, settings)


def test_redirecciones_se_anotan_y_se_limitan(settings: Settings) -> None:
    with respx.mock() as mock:
        mock.get(URL_DECA).respond(302, headers={"location": "https://otro.test/final.pdf"})
        mock.get("https://otro.test/final.pdf").respond(200, content=pdf_tercero())
        d = terceros.descargar_pdf(URL_DECA, settings)
    assert d.pdf.startswith(b"%PDF") and d.redirecciones == ["https://otro.test/final.pdf"]
    with respx.mock() as mock:
        mock.get(url__startswith="https://otro.test/").respond(302, headers={"location": "https://otro.test/x"})
        with pytest.raises(terceros.DescargaFallida, match="demasiadas"):
            terceros.descargar_pdf("https://otro.test/inicio", settings)


@pytest.mark.parametrize("respuesta, motivo", [
    (httpx.Response(200, html="<html>Inicia sesión</html>"), "no descarga el PDF directamente"),
    (httpx.Response(403), "HTTP 403"),
    (httpx.Response(200, content=b"%PDF-" + b"0" * (terceros.MAX_BYTES_PDF + 1)), "6 MB"),
])
def test_respuesta_que_no_es_un_pdf_valido(settings: Settings, respuesta: httpx.Response, motivo: str) -> None:
    with respx.mock() as mock:
        mock.get(URL_DECA).mock(return_value=respuesta)
        with pytest.raises(terceros.DescargaFallida, match=motivo):
            terceros.descargar_pdf(URL_DECA, settings)


def test_html_no_crea_registro_y_avisa_urgente_a_oficina(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, oficina: Usuario,
) -> None:
    red.deca.respond(200, html="<html><button>Descargar</button></html>")
    with pytest.raises(terceros.DescargaFallida):
        terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    assert conn.execute("SELECT COUNT(*) FROM decas_terceros").fetchone()[0] == 0
    filas = _pendientes(conn)
    assert {f["tipo"] for f in filas} == {"validacion_error"}
    assert [f["chat_id"] for f in filas] == [CHAT_LUCIA, GRUPO_OFICINA, CHAT_OFICINA]
    assert json.loads(filas[0]["datos_json"])["url"] == URL_DECA
    telegram.procesar_cola(conn, settings)
    texto = red.textos()[0]
    assert "URGENTE" in texto and URL_DECA in texto
    fallo = conn.execute("SELECT * FROM auditoria WHERE accion = 'importar_tercero_fallido'").fetchone()
    assert fallo is not None and fallo["usuario"] == "lucia"


def test_pdf_valido_se_importa_con_hash_auditoria_y_aviso(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, oficina: Usuario,
) -> None:
    res = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    t = res.tercero
    assert res.nuevo and t.validacion_estado == "ok", t.avisos
    copia = settings.data_dir / (t.ruta_pdf or "")
    assert copia.read_bytes() == pdf_tercero() and len(t.sha256) == 64 and t.url_origen == URL_DECA
    assert t.conductor_id == lucia.id and t.cargador == "Graneles Ejemplo S.L."
    assert t.matricula_tractora == "1234KLM" and t.envios[0].destino == "Polígono A Granxa"
    linea = conn.execute("SELECT * FROM auditoria WHERE accion = 'importar_tercero'").fetchone()
    assert json.loads(linea["despues_json"])["tercero_id"] == t.id
    # El modelo solo recibe texto, nunca imágenes ni el PDF
    cuerpo = json.loads(red.openrouter.calls.last.request.content)
    assert cuerpo["provider"] == {"zdr": True} and cuerpo["model"] == settings.openrouter_model_texto
    # Los gemini 3.x razonan ~1.500 tokens antes del JSON: con 1.200 se cortaba (2026-10-22)
    assert cuerpo["max_tokens"] == openrouter.MAX_TOKENS_LECTURA
    contenido = cuerpo["messages"][1]["content"]
    assert isinstance(contenido, str) and "DOCUMENTO DE CONTROL" in contenido
    assert [(f["tipo"], f["chat_id"]) for f in _pendientes(conn)] == [
        ("importado", CHAT_LUCIA), ("importado", GRUPO_OFICINA), ("importado", CHAT_OFICINA)]


ENVIO_GRANELES = {"origen": "Ríomar", "destino": "Fontelo", "naturaleza": "Cebada", "peso_o_magnitud": "30.060 kg",
               "numero_albaran": "GPX/100959"}


def test_numero_de_albaran_del_tercero_se_guarda_y_se_ve(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    red: Red, oficina: Usuario,
) -> None:
    """Criterio del asesor (2026-10-22): junto al PDF del cargador se registra su nº de albarán."""
    red.openrouter.return_value = _modelo(_lectura(settings, envios=[ENVIO_GRANELES]))
    t = terceros.importar_desde_url(conn, settings, oficina, URL_DECA).tercero
    assert t.envios[0].numero_albaran == "GPX/100959"
    cuerpo = json.loads(red.openrouter.calls.last.request.content)
    esquema_envio = cuerpo["response_format"]["json_schema"]["schema"]["properties"]["envios"]["items"]
    assert "numero_albaran" in esquema_envio["required"]
    assert "GPX/100959" in login("oficina", "1234").get(f"/terceros/{t.id}").text


def test_releer_completa_lo_leido_sin_tocar_el_pdf_y_queda_auditado(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, oficina: Usuario,
) -> None:
    """2026-10-22: OpenRouter retiró el modelo de texto (404) y los DeCA importados quedaron sin datos; se
    vuelven a leer desde la copia guardada, que no cambia."""
    red.openrouter.return_value = httpx.Response(404, json={"error": {"message": "No endpoints found"}})
    t = terceros.importar_desde_url(conn, settings, oficina, URL_DECA).tercero
    assert t.validacion_estado == "error" and t.envios == []
    copia = (settings.data_dir / (t.ruta_pdf or "")).read_bytes()
    red.openrouter.return_value = _modelo(_lectura(settings, envios=[ENVIO_GRANELES]))
    r = terceros.releer(conn, settings, t.id, oficina)
    assert r.envios[0].numero_albaran == "GPX/100959" and r.matricula_tractora == "1234KLM"
    assert r.fecha_transporte == _hoy(settings) and r.validacion_estado == "ok", r.avisos
    assert (r.sha256, r.ruta_pdf, r.url_origen, r.guardado_en) == (t.sha256, t.ruta_pdf, t.url_origen, t.guardado_en)
    assert (settings.data_dir / (r.ruta_pdf or "")).read_bytes() == copia
    linea = conn.execute("SELECT * FROM auditoria WHERE accion = 'releer_tercero'").fetchone()
    assert json.loads(linea["antes_json"])["registro"]["validacion_estado"] == "error"


@pytest.mark.parametrize(("nombre", "nif", "estado"), [
    ("TRANSPORTES EJEMPLO", NIF_TRANSPORTISTA, "ok"),
    (None, None, "error"),  # sin nombre leído no se adivina
    ("TRANSPORTES OTRO S.L.", None, "error"),  # otro transportista: nuestro NIF en el PDF no lo convierte en nosotros
    ("HERMANOS EJEMPLO PÉREZ", None, "error"),  # tampoco si solo comparte una palabra
])
def test_nif_del_transportista_que_el_modelo_no_lee_se_recupera_del_texto_solo_si_somos_nosotros(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, nombre: str | None, nif: str | None,
    estado: str,
) -> None:
    """Algún cargador pega nuestro NIF al rótulo vecino («DESTINATARIO<NIF>») y el modelo lo deja a null."""
    texto = (f"TRANSPORTISTA EFECTIVO DESTINATARIO{NIF_TRANSPORTISTA} PIEJEM-AREA 33TRANSPORTES EJEMPLO "
             "MATRICULA 1234KLM Remolque: R9876BCD")
    red.deca.return_value = httpx.Response(200, content=pdf_tercero(texto),
                                           headers={"content-type": "application/pdf"})
    red.openrouter.return_value = _modelo(_lectura(settings, transportista_nombre=nombre, transportista_nif=None))
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    assert t.transportista_nif == nif and t.validacion_estado == estado, t.avisos


def test_tractora_que_el_modelo_no_lee_se_recupera_del_texto(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    """El texto del PDF mezcla columnas («MATRICULA Bultos: Lote Fab. 1: 4521BBB 0») y el modelo a veces devuelve
    la tractora a null."""
    texto = (f"DOCUMENTO DE CONTROL {NIF_TRANSPORTISTA} MATRICULA Bultos: Lote Fab. 1: 1234KLM 0 "
             "Remolque: R9876BCD Peso Palets: 0")
    red.deca.return_value = httpx.Response(200, content=pdf_tercero(texto),
                                           headers={"content-type": "application/pdf"})
    red.openrouter.return_value = _modelo(_lectura(settings, matricula_tractora=None,
                                                   matricula_semirremolque="R9876BCD"))
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    assert t.matricula_tractora == "1234KLM" and t.matricula_semirremolque == "R9876BCD"
    assert t.validacion_estado == "ok", t.avisos


def test_url_repetida_no_duplica_ni_avisa_si_no_cambio(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    primero = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    avisos = len(_pendientes(conn))
    segundo = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    assert not segundo.nuevo and not segundo.cambiado and segundo.tercero.id == primero.tercero.id
    assert red.deca.call_count == 2  # se vuelve a descargar solo para comparar
    assert red.openrouter.call_count == 1  # pero no se vuelve a leer
    assert conn.execute("SELECT COUNT(*) FROM decas_terceros").fetchone()[0] == 1
    assert len(_pendientes(conn)) == avisos


def test_url_corregida_en_origen_avisa_una_vez(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, oficina: Usuario,
) -> None:
    """El emisor corrige el DeCA y lo publica en la misma URL: la copia guardada queda desfasada."""
    primero = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    avisos = len(_pendientes(conn))
    red.deca.respond(200, content=pdf_tercero(TEXTO_PDF + " CORREGIDO"), headers={"content-type": "application/pdf"})
    segundo = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    assert segundo.cambiado and not segundo.nuevo and segundo.tercero.id == primero.tercero.id
    nuevos = _pendientes(conn)[avisos:]
    assert {(f["tipo"], f["chat_id"]) for f in nuevos} == {
        ("validacion_error", CHAT_LUCIA), ("validacion_error", GRUPO_OFICINA), ("validacion_error", CHAT_OFICINA)}
    assert "ha cambiado" in json.loads(nuevos[0]["datos_json"])["motivo"]
    assert terceros.obtener(conn, primero.tercero.id).sha256 == primero.tercero.sha256  # la copia no se toca
    assert terceros.importar_desde_url(conn, settings, lucia, URL_DECA).cambiado  # sigue desfasado...
    assert len(_pendientes(conn)) == avisos + len(nuevos)  # ...pero no se repite el aviso


def test_url_repetida_sin_red_devuelve_la_copia(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    primero = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    red.deca.respond(503)
    segundo = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    assert segundo.tercero.id == primero.tercero.id and not segundo.cambiado


def test_mismo_pdf_con_otra_url_avisa_de_duplicado(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    red.mock.get("https://otro.test/copia.pdf").respond(200, content=pdf_tercero())
    primero = terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    segundo = terceros.importar_desde_url(conn, settings, lucia, "https://otro.test/copia.pdf")
    assert segundo.nuevo and segundo.tercero.validacion_estado == "aviso"
    assert any(f"#{primero.tercero.id}" in a for a in segundo.tercero.avisos)


def test_pdf_sin_texto_avisa_y_no_llama_al_modelo(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    red.deca.respond(200, content=pdf_escaneado())
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    assert red.openrouter.call_count == 0
    assert any("escaneado" in a for a in t.avisos) and t.validacion_estado == "error"  # sin datos del art. 6


def test_pdf_de_mas_de_5_mb_avisa(conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario) -> None:
    red.deca.respond(200, content=pdf_tercero(relleno=5 * 1024 * 1024))
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    assert t.validacion_estado == "aviso" and any("5 MB" in a for a in t.avisos)


def test_error_de_openrouter_queda_como_error_de_validacion(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    red.openrouter.return_value = httpx.Response(500, json={"error": "boom"})
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    assert t.validacion_estado == "error" and "No se pudieron leer los datos" in t.avisos[0]
    assert {f["tipo"] for f in _pendientes(conn)} == {"validacion_error"}


# ---------------------------------------------------------------- validación determinista


def _validar(settings: Settings, **cambios: Any) -> list[validacion_terceros.Comprobacion]:  # type: ignore[name-defined]
    opciones: dict[str, Any] = {"tamano": 1000, "nif_empresa": NIF_TRANSPORTISTA,
                                "matriculas_flota": {"1234KLM", "R9876BCD", "5678XYZ"},
                                "matricula_habitual": "1234KLM", "hoy": _hoy(settings)}
    lectura = _lectura(settings, **{k: v for k, v in cambios.items() if k not in opciones and k != "pdf"})
    opciones.update({k: v for k, v in cambios.items() if k in opciones})
    # Por defecto el PDF dice lo mismo que el modelo; el cotejo se prueba aparte.
    texto = " ".join(str(v) for v in lectura.values() if isinstance(v, str))
    pdf = cambios.get("pdf", TextoPdf(texto=texto, creation_date="D:20261002", legible=True))
    return validacion_terceros.validar(LecturaTercero(**lectura), pdf, **opciones)


def _resultado(c: list[Any], clave: str) -> str:
    return next(x.resultado for x in c if x.clave == clave)


def test_validacion_todo_correcto_es_ok(settings: Settings) -> None:
    c = _validar(settings)
    assert validacion_terceros.peor(c) == "ok", [x.texto for x in c if x.resultado != "ok"]


def test_validacion_nif_transportista_distinto_es_error(settings: Settings) -> None:
    c = _validar(settings, transportista_nif="B-99 999 999")
    assert _resultado(c, "nif_transportista") == "error" and validacion_terceros.peor(c) == "error"
    assert _resultado(_validar(settings, transportista_nif=NIF_TRANSPORTISTA.lower()), "nif_transportista") == "ok"


def test_validacion_matriculas(settings: Settings) -> None:
    assert _resultado(_validar(settings, matricula_tractora="0000 AAA"), "matricula_tractora") == "error"
    otra = _validar(settings, matricula_tractora="5678-XYZ")  # de la flota, pero no la habitual
    assert _resultado(otra, "matricula_tractora") == "aviso" and validacion_terceros.peor(otra) == "aviso"
    assert _resultado(_validar(settings, matricula_semirremolque="ZZ1"), "matricula_semirremolque") == "error"


def test_validacion_dato_del_modelo_que_no_esta_en_el_pdf_es_error(settings: Settings) -> None:
    """El modelo alucina o obedece un texto inyectado: dice que somos el transportista y da una matrícula de la flota,
    pero el PDF habla de otro transportista y otro camión."""
    pdf = TextoPdf(texto="Transportista Otro S.L. NIF A99999999 tractora 9999ZZZ semirremolque R-9876-BCD",
                   creation_date="D:20261002", legible=True)
    c = _validar(settings, pdf=pdf)
    assert _resultado(c, "nif_transportista") == "error" and _resultado(c, "matricula_tractora") == "error"
    assert _resultado(c, "matricula_semirremolque") == "ok"
    assert validacion_terceros.peor(c) == "error"


def test_validacion_fecha_distinta_de_hoy_es_aviso(settings: Settings) -> None:
    c = _validar(settings, fecha_transporte=(_hoy(settings) + timedelta(days=1)).isoformat())
    assert _resultado(c, "fecha") == "aviso" and validacion_terceros.peor(c) == "aviso"


@pytest.mark.parametrize("campo, letra", [
    ("cargador_nif", "art6_a"), ("transportista_nombre", "art6_b"), ("fecha_transporte", "art6_f"),
    ("matricula_tractora", "art6_g"),
])
def test_validacion_falta_dato_del_art6_es_error(settings: Settings, campo: str, letra: str) -> None:
    c = _validar(settings, **{campo: None})
    assert _resultado(c, letra) == "error" and validacion_terceros.peor(c) == "error"


def test_validacion_envio_incompleto_y_autorizacion_no_aplica(settings: Settings) -> None:
    c = _validar(settings, envios=[{"origen": "Bouzas", "destino": None, "naturaleza": "x",
                                    "peso_o_magnitud": None}])
    assert _resultado(c, "art6_c") == "error" and _resultado(c, "art6_d") == "error"
    assert _resultado(c, "art6_e") == "ok"
    assert "art. 7.3" in next(x.texto for x in _validar(settings, fecha_transporte=None) if x.clave == "art6_f")


def test_validacion_sin_metadatos_ni_nif_configurado(settings: Settings) -> None:
    sin_meta = TextoPdf(texto="texto", creation_date=None, legible=True)
    assert _resultado(_validar(settings, pdf=sin_meta), "metadatos") == "aviso"
    assert _resultado(_validar(settings, nif_empresa=None), "nif_transportista") == "aviso"


# ---------------------------------------------------------------- cola de Telegram


def test_generar_encola_conductor_y_oficina_aunque_telegram_caiga(
    conn: sqlite3.Connection, settings: Settings, hacer_form: Callable[..., DecaForm],
    oficina: Usuario, lucia: Usuario,
) -> None:
    borrador = decas.crear_borrador(conn, hacer_form(conductor_id=lucia.id), oficina, settings)
    with respx.mock() as mock:
        mock.post(url__startswith=API).mock(side_effect=httpx.ConnectError("sin red"))
        deca = decas.generar(conn, settings, borrador.id, oficina)
        assert deca.estado == "generado"  # Telegram caído no afecta al DeCA
        assert [(f["tipo"], f["chat_id"]) for f in _pendientes(conn)] == [
            ("generado", CHAT_LUCIA), ("generado", GRUPO_OFICINA), ("generado", CHAT_OFICINA)]
        ahora = ahora_utc()
        r = telegram.procesar_cola(conn, settings, ahora)
    assert r == {"enviadas": 0, "reintentar": 3, "agotadas": 0}
    fila = _pendientes(conn)[0]
    assert fila["estado"] == "pendiente" and fila["intentos"] == 1
    assert fila["proximo_intento_en"] == iso_utc(ahora + timedelta(minutes=1))


def test_conductor_sin_telegram_solo_encola_oficina(
    conn: sqlite3.Connection, settings: Settings, hacer_form: Callable[..., DecaForm], oficina: Usuario,
) -> None:
    celia = fichas.crear_usuario(conn, nombre="Celia", usuario="celia", pin="5678", rol="conductor")
    borrador = decas.crear_borrador(conn, hacer_form(conductor_id=celia.id), oficina, settings)
    decas.generar(conn, settings, borrador.id, oficina)
    assert [f["chat_id"] for f in _pendientes(conn)] == [GRUPO_OFICINA, CHAT_OFICINA]


def test_reintentos_crecientes_y_error_tras_cinco(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    solo_grupo = settings  # sin usuarios vinculados: una fila, la del grupo
    d = deca_generado()
    [fila] = _pendientes(conn)
    assert fila["deca_id"] == d.id and fila["chat_id"] == GRUPO_OFICINA
    ahora = ahora_utc()
    esperas = []
    with respx.mock() as mock:
        mock.post(url__startswith=API).respond(500, json={"ok": False, "description": "Internal"})
        for _ in range(5):
            telegram.procesar_cola(conn, solo_grupo, ahora)
            fila = _pendientes(conn)[0]
            siguiente = datetime.fromisoformat(fila["proximo_intento_en"])
            esperas.append(int((siguiente - ahora).total_seconds() // 60))
            ahora = siguiente
    assert fila["estado"] == "error" and fila["intentos"] == 5 and "500" in fila["ultimo_error"]
    assert esperas[:4] == [1, 2, 4, 8]
    assert [n["id"] for n in notificaciones.con_error(conn)] == [fila["id"]]
    assert telegram.procesar_cola(conn, solo_grupo, ahora + timedelta(hours=1))["enviadas"] == 0


def test_429_respeta_retry_after(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    deca_generado()
    ahora = ahora_utc()
    with respx.mock() as mock:
        mock.post(url__startswith=API).respond(429, json={"ok": False, "error_code": 429,
                                                          "description": "Too Many Requests: retry after 37",
                                                          "parameters": {"retry_after": 37}})
        telegram.procesar_cola(conn, settings, ahora)
    assert _pendientes(conn)[0]["proximo_intento_en"] == iso_utc(ahora + timedelta(seconds=37))


def test_fila_reservada_no_se_envia_dos_veces(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca], red: Red,
) -> None:
    deca_generado()
    ahora = ahora_utc()
    assert len(notificaciones.reservar(conn, ahora)) == 1
    assert telegram.procesar_cola(conn, settings, ahora)["enviadas"] == 0  # la tiene otro proceso
    # Carrera: otro proceso la reclamó entre la consulta y el UPDATE → este no la reclama
    [fila] = _pendientes(conn)
    assert fila["estado"] == "enviando" and not notificaciones.reclamar(conn, fila["id"], iso_utc(ahora))
    # Si ese proceso murió, a los 10 minutos vuelve a estar disponible
    assert telegram.procesar_cola(conn, settings, ahora + timedelta(minutes=11))["enviadas"] == 1


def test_oficina_recibe_la_tanda_ordenada_por_fecha_y_el_conductor_al_instante(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca], red: Red,
    oficina: Usuario, lucia: Usuario,
) -> None:
    """Tres DeCA generados en dos minutos, para mañana, hoy y mañana, cada uno en su petición seguida de su
    envío. Antes, oficina los veía por orden de generación."""
    s = settings.model_copy(update={"telegram_oficina_espera_min": 2})
    hoy = _hoy(settings)
    numeros: dict[str, int] = {}
    for dias in (1, 0, 1):
        d = deca_generado(oficina, conductor_id=lucia.id, fecha_transporte=hoy + timedelta(days=dias))
        numeros[d.numero] = dias
        telegram.procesar_cola(conn, s, ahora_utc())  # BackgroundTasks tras la petición

    def recibidos(chat: str) -> list[int]:
        calls = red.mock.routes["sendDocument"].calls
        return [numeros[re.search(r"\d{2}-\d{5}", _campo(c.request, "caption") or "").group(0)]  # type: ignore[union-attr]
                for c in calls if _campo(c.request, "chat_id") == chat]

    assert recibidos(CHAT_LUCIA) == [1, 0, 1]  # el conductor, al instante y en orden de generación
    assert recibidos(GRUPO_OFICINA) == [] and recibidos(CHAT_OFICINA) == []  # oficina espera la tanda
    telegram.procesar_cola(conn, s, ahora_utc() + timedelta(minutes=3))  # cron, pasado el silencio
    assert recibidos(GRUPO_OFICINA) == [0, 1, 1] and recibidos(CHAT_OFICINA) == [0, 1, 1]


def test_web_generar_envia_por_la_cola(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    red: Red, oficina: Usuario, lucia: Usuario, cargador: Cargador,
) -> None:
    c = login("oficina", "1234")
    r = c.post("/decas/nuevo/manual")
    deca_id = int(re.search(r"/decas/(\d+)", r.headers["location"]).group(1))  # type: ignore[union-attr]
    datos = {"cargador_id": str(cargador.id), "fecha_transporte": _hoy(settings).isoformat(),
             "matricula_tractora": "1234KLM", "matricula_semirremolque": "R9876BCD",
             "conductor_id": str(lucia.id), "envio_origen": ["Vigo"],
             "envio_destino": ["Porriño"], "envio_naturaleza": ["Acero"], "envio_peso_kg": ["100"],
             "envio_magnitud_alternativa": [""], "envio_foto_id": [""]}
    assert "msg=generado" in c.post(f"/decas/{deca_id}/generar", data=datos).headers["location"]
    assert red.chats("sendDocument") == [CHAT_LUCIA, GRUPO_OFICINA, CHAT_OFICINA]
    assert red.chats("sendPhoto") == [CHAT_LUCIA, GRUPO_OFICINA, CHAT_OFICINA]  # QR propio
    assert {f["estado"] for f in _pendientes(conn)} == {"enviado"}


def test_cli_telegram_cola(conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
                           red: Red, monkeypatch: pytest.MonkeyPatch) -> None:
    from deca import __main__ as cli

    deca_generado()
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    assert cli.main(["telegram-cola"]) == 0
    assert _pendientes(conn)[0]["estado"] == "enviado"


# ---------------------------------------------------------------- envío de un DeCA de tercero


def test_aviso_de_tercero_lleva_copia_y_qr_original(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, oficina: Usuario,
) -> None:
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    telegram.procesar_cola(conn, settings)
    docs = red.mock.routes["sendDocument"].calls
    assert red.chats("sendDocument") == [CHAT_LUCIA, GRUPO_OFICINA, CHAT_OFICINA]
    assert pdf_tercero() in docs[0].request.content
    caption = _campo(docs[0].request, "caption") or ""
    assert "Emitido por Graneles Ejemplo" in caption and URL_DECA in caption and f"/terceros/{t.id}" in caption
    foto = red.mock.routes["sendPhoto"].calls[0].request.content
    png = foto[foto.index(b"\x89PNG"):]
    assert qr_lector.urls_en_foto(png) == [URL_DECA]  # el QR es el del tercero, no uno nuestro


# ---------------------------------------------------------------- bot


def _webhook(c: TestClient, mensaje: dict[str, Any], chat_id: str, tipo: str = "private") -> None:
    update = {"update_id": 1, "message": {"message_id": 7, "chat": {"id": int(chat_id), "type": tipo}, **mensaje}}
    r = c.post(f"/telegram/webhook/{SECRETO}", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": SECRETO})
    assert r.status_code == 200


def test_bot_enlace_importa_y_envia(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario, oficina: Usuario,  # noqa: F811
) -> None:
    _webhook(client, {"text": f"Mira {URL_DECA}."}, CHAT_LUCIA)
    [t] = terceros.listar(conn)
    assert t.url_origen == URL_DECA and t.conductor_id == lucia.id
    assert red.chats("sendDocument") == [CHAT_LUCIA, GRUPO_OFICINA, CHAT_OFICINA]
    # Repetido: se le reenvía solo a quien lo manda
    _webhook(client, {"text": URL_DECA}, CHAT_LUCIA)
    assert red.chats("sendDocument")[-1] == CHAT_LUCIA and len(red.chats("sendDocument")) == 4
    assert "Ya importado" in (_campo(red.mock.routes["sendDocument"].calls.last.request, "caption") or "")


def test_bot_enlace_que_falla_avisa_al_conductor_y_a_oficina(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario, oficina: Usuario,  # noqa: F811
) -> None:
    red.deca.respond(200, html="<html>login</html>")
    _webhook(client, {"text": URL_DECA}, CHAT_LUCIA)
    textos = red.textos()
    assert any("URGENTE" in x for x in textos) and any("Llama a la oficina" in x for x in textos)


def test_bot_foto_del_qr_importa(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario, oficina: Usuario,  # noqa: F811
) -> None:
    red.archivos["f1"] = qr.qr_png(URL_DECA)
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": len(red.archivos["f1"])}]}, CHAT_LUCIA)
    assert [t.url_origen for t in terceros.listar(conn)] == [URL_DECA]
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0  # no se creó borrador


def test_bot_foto_con_qr_que_no_es_deca_sigue_como_albaran(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario, cargador: Cargador,  # noqa: F811
) -> None:
    red.mock.get("https://otro.test/web").respond(200, html="<html>web del puerto</html>")
    red.archivos["f1"] = qr.qr_png("https://otro.test/web")
    red.openrouter.return_value = httpx.Response(500)  # lectura del albarán fallida: borrador vacío
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": len(red.archivos["f1"])}]}, CHAT_LUCIA)
    assert terceros.listar(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM decas WHERE estado = 'borrador'").fetchone()[0] == 1
    assert not _pendientes(conn)  # sin aviso urgente a oficina
    # Un solo mensaje: el borrador. Que el QR no fuera un DeCA no se cuenta (al conductor no le aporta nada)
    assert len(red.textos()) == 1 and "Borrador creado" in red.textos()[0]


def test_bot_pdf_como_archivo_usa_el_qr_incrustado(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
) -> None:
    red.archivos["doc1"] = pdf_tercero(qr_url=URL_DECA)
    _webhook(client, {"document": {"file_id": "doc1", "mime_type": "application/pdf",
                                   "file_size": len(red.archivos["doc1"])}}, CHAT_LUCIA)
    [t] = terceros.listar(conn)
    assert t.url_origen == URL_DECA and red.deca.call_count == 0


def test_bot_pdf_sin_vincular_no_descarga(client: TestClient, red: Red) -> None:  # noqa: F811
    red.archivos["doc1"] = pdf_tercero()
    _webhook(client, {"document": {"file_id": "doc1", "mime_type": "application/pdf"}}, "9999")
    assert "vincula" in red.textos()[0] and red.mock.routes["sendDocument"].call_count == 0


def test_hoy_en_el_grupo_de_oficina_lista_todo(
    client: TestClient, conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,  # noqa: F811
) -> None:
    terceros.importar_desde_url(conn, settings, lucia, URL_DECA)
    _webhook(client, {"text": "/hoy"}, GRUPO_OFICINA, tipo="supergroup")
    assert "Emitido por Graneles Ejemplo" in red.textos()[-1]
    antes = len(red.textos())
    _webhook(client, {"text": "/hoy"}, "-100555", tipo="group")  # otro grupo: ignorado
    assert len(red.textos()) == antes


# ---------------------------------------------------------------- web


def test_api_importar_y_detalle(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
) -> None:
    c = login("lucia", "5678")
    r = c.post("/api/terceros/importar", json={"url": URL_DECA})
    assert r.status_code == 200, r.text
    datos = r.json()
    assert datos["ok"] and datos["nuevo"] and datos["estado"] == "ok"
    assert datos["emisor"].startswith("Graneles Ejemplo")
    assert datos["ruta"] == "Terminal de Bouzas → Polígono A Granxa"
    detalle = c.get(datos["detalle"])
    assert detalle.status_code == 200 and "Emitido por Graneles Ejemplo" in detalle.text
    pdf = c.get(f"{datos['detalle']}/pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    png = c.get(f"{datos['detalle']}/qr.png")
    assert qr_lector.urls_en_foto(png.content) == [URL_DECA]
    inicio = c.get("/conductor")
    assert "Emitido por Graneles Ejemplo" in inicio.text
    # Un solo botón grande (la foto decide si es un DeCA ajeno); el escáner queda como enlace secundario
    assert "Foto del albarán" in inicio.text and "Añadir DeCA externo" not in inicio.text
    assert 'href="/conductor/escanear"' in inicio.text and c.get("/conductor/escanear").status_code == 200


def test_detalle_de_tercero_compacto_para_el_conductor_y_completo_para_oficina(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, oficina: Usuario,
) -> None:
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    movil = login("lucia", "5678").get(f"/terceros/{t.id}").text
    assert "Abrir PDF" in movil and "/qr.png" in movil and "Graneles Ejemplo" in movil
    assert "Comprobaciones" not in movil and "Datos leídos" not in movil
    escritorio = login("oficina", "1234").get(f"/terceros/{t.id}").text
    assert "Comprobaciones" in escritorio and "Datos leídos" in escritorio


def test_api_importar_fallo_devuelve_motivo_y_telefono(
    login: Callable[[str, str], TestClient], red: Red, lucia: Usuario,  # noqa: F811
) -> None:
    c = login("lucia", "5678")
    r = c.post("/api/terceros/importar", json={"url": "http://graneles.test/deca.pdf"})
    assert r.status_code == 422 and "https" in r.json()["motivo"] and r.json()["telefono"] == "+34986000000"


def test_api_importar_foto(login: Callable[[str, str], TestClient], conn: sqlite3.Connection,  # noqa: F811
                           red: Red, lucia: Usuario) -> None:
    c = login("lucia", "5678")
    r = c.post("/api/terceros/importar-foto", files={"foto": ("qr.png", qr.qr_png(URL_DECA), "image/png")})
    assert r.status_code == 200 and r.json()["ok"], r.text
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), "white").save(buf, format="JPEG")
    r = c.post("/api/terceros/importar-foto", files={"foto": ("nada.jpg", buf.getvalue(), "image/jpeg")})
    assert r.status_code == 422 and "QR" in r.json()["motivo"]


def _albaran_jpeg(tono: int = 230) -> bytes:
    """Foto de albarán sin ningún QR (``tono`` distinto = foto distinta)."""
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (tono, tono, tono)).save(buf, format="JPEG")
    return buf.getvalue()


def _modelo_ve_qr(settings: Settings) -> httpx.Response:
    """Lectura del albarán en la que el modelo dice que se ve el QR «DeCA» (foto lejana o movida)."""
    return _modelo(_lectura(settings, tiene_qr=True, tiene_qr_deca=True))


def _alta_por_foto(c: TestClient, *fotos: bytes) -> httpx.Response:
    return c.post("/decas/nuevo/foto", files=[("fotos", (f"f{i}.png", f, "image/png")) for i, f in enumerate(fotos)])


def _lecturas_de_albaran(red: Red) -> int:
    """Llamadas de visión a OpenRouter (la importación de un tercero hace otra, solo de texto)."""
    return sum(b"image_url" in c.request.content for c in red.openrouter.calls)


def test_web_foto_del_qr_del_cargador_guarda_su_deca_y_no_crea_borrador(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
    oficina: Usuario, cargador: Cargador,
) -> None:
    """Albarán con el QR del DeCA que ya emitió el cargador: se guarda su copia, no se duplica."""
    c = login("lucia", "5678")
    r = _alta_por_foto(c, qr.qr_png(URL_DECA))
    [t] = terceros.listar(conn)
    assert t.url_origen == URL_DECA and t.conductor_id == lucia.id
    assert r.status_code == 303 and r.headers["location"] == f"/terceros/{t.id}"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    assert _lecturas_de_albaran(red) == 0  # la foto no se manda a leer como albarán
    assert red.chats("sendDocument") == [CHAT_LUCIA, GRUPO_OFICINA, CHAT_OFICINA]  # la cola se procesa ya


def test_web_foto_con_qr_que_no_es_deca_sigue_como_albaran(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    red.mock.get("https://otro.test/web").respond(200, html="<html>web del puerto</html>")
    red.openrouter.return_value = _modelo_ve_qr(settings)  # el QR se descifró: aunque el modelo lo vea, no es ilegible
    c = login("lucia", "5678")
    r = _alta_por_foto(c, qr.qr_png("https://otro.test/web"))
    assert terceros.listar(conn) == []
    [fila] = conn.execute("SELECT id FROM decas WHERE estado = 'borrador'").fetchall()
    assert r.headers["location"] == f"/decas/{fila['id']}/editar"  # sin aviso: al conductor no le aporta nada
    assert _lecturas_de_albaran(red) == 1
    assert not _pendientes(conn)  # sin aviso urgente a oficina: era un albarán con su propio QR


def _foto_con_dos_qr(url_arriba: str, url_abajo: str) -> bytes:
    a, b = (Image.open(io.BytesIO(qr.qr_png(u))).convert("RGB") for u in (url_arriba, url_abajo))
    lienzo = Image.new("RGB", (max(a.width, b.width) + 40, a.height + b.height + 60), "white")
    lienzo.paste(a, (20, 20))
    lienzo.paste(b, (20, a.height + 40))
    buf = io.BytesIO()
    lienzo.save(buf, format="PNG")
    return buf.getvalue()


def test_web_foto_con_dos_qr_prueba_todas_las_url_hasta_dar_con_el_deca(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
    oficina: Usuario, cargador: Cargador,
) -> None:
    """El albarán puede llevar dos QR: uno del albarán y el del DeCA. El primero que sea URL puede no ser
    el del DeCA."""
    red.mock.get("https://otro.test/albaran").respond(200, html="<html>consulta del albarán</html>")
    c = login("lucia", "5678")
    r = _alta_por_foto(c, _foto_con_dos_qr("https://otro.test/albaran", URL_DECA))
    [t] = terceros.listar(conn)
    assert t.url_origen == URL_DECA and r.headers["location"] == f"/terceros/{t.id}"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0




def _ficheros_foto(settings: Settings) -> list[Path]:
    return list(settings.fotos_dir.rglob("*.jpg"))


def test_web_qr_visible_pero_ilegible_pide_repetir_la_foto(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    red.openrouter.return_value = _modelo_ve_qr(settings)
    c = login("lucia", "5678")
    r = _alta_por_foto(c, _albaran_jpeg(), _albaran_jpeg(200))  # ninguna con un QR descifrable
    assert r.headers["location"] == "/decas/nuevo?msg=qr_ilegible"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM fotos").fetchone()[0] == 0
    assert _ficheros_foto(settings) == []  # la foto descartada no se queda en disco
    assert "Seguir sin comprobar el QR" in c.get("/decas/nuevo?msg=qr_ilegible").text
    assert "Seguir sin comprobar el QR" not in c.get("/decas/nuevo").text


def _foto_con_qr_xml() -> bytes:
    """Albarán visto de lejos: solo se descifra el QR grande de abajo (un XML, no una URL) y no casa con
    ``REGEX_DECA_PAPEL`` (lleva ``numero=``, no ``alb=``)."""
    return qr.qr_png('<?xml version="1.0" encoding="UTF-8"?><alb numero="GPX/293474"/>')


@pytest.mark.deca_papel
def test_web_qr_grande_legible_no_vale_si_el_qr_deca_no_se_lee(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Con dos QR solo importa el rotulado «DeCA». Que el lector descifre el otro (XML) no basta."""
    red.openrouter.return_value = _modelo_ve_qr(settings)
    c = login("lucia", "5678")
    r = _alta_por_foto(c, _foto_con_qr_xml())
    assert r.headers["location"] == "/decas/nuevo?msg=qr_ilegible"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    assert "«DeCA»" in c.get("/decas/nuevo?msg=qr_ilegible").text


def test_web_un_qr_que_no_es_el_deca_nunca_rechaza_la_foto(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Albarán de otro cargador (p. ej. TXPM) con un QR propio ilegible y sin rótulo «DeCA»: sigue como albarán."""
    red.openrouter.return_value = _modelo(_lectura(settings, tiene_qr=True, tiene_qr_deca=False))
    c = login("lucia", "5678")
    r = _alta_por_foto(c, _albaran_jpeg())
    assert r.headers["location"].endswith("/editar")
    assert conn.execute("SELECT COUNT(*) FROM decas WHERE estado = 'borrador'").fetchone()[0] == 1


def test_web_segundo_intento_tras_qr_ilegible_sigue_sin_comprobar_el_qr(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Repetir la misma foto no arregla un QR ilegible: el segundo intento de la misma persona pasa y
    queda en la auditoría (sin pulsar la casilla)."""
    red.openrouter.return_value = _modelo_ve_qr(settings)
    c = login("lucia", "5678")
    r1 = _alta_por_foto(c, _albaran_jpeg())
    assert r1.headers["location"] == "/decas/nuevo?msg=qr_ilegible"
    r2 = _alta_por_foto(c, _albaran_jpeg())  # sin sin_qr
    assert r2.headers["location"].endswith("/editar")
    acciones = [f["accion"] for f in conn.execute("SELECT accion FROM auditoria WHERE usuario = 'lucia' ORDER BY id")]
    assert "qr_ilegible" in acciones and "qr_sin_comprobar" in acciones


def test_web_qr_ilegible_de_otro_usuario_o_fuera_de_ventana_no_exime(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, oficina: Usuario, cargador: Cargador,
) -> None:
    red.openrouter.return_value = _modelo_ve_qr(settings)
    c = login("lucia", "5678")  # ``login`` devuelve siempre el mismo cliente: se vuelve a entrar en cada cambio
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible"
    c = login("oficina", "1234")  # el rechazo de lucia no exime a otra persona
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible"
    # el rechazo de lucia caducó: fuera de la ventana vuelve a comprobarse
    antes = iso_utc(ahora_utc() - timedelta(minutes=captura.MINUTOS_QR_ILEGIBLE + 1))
    conn.execute("DROP TRIGGER auditoria_solo_insert_upd")
    conn.execute("UPDATE auditoria SET fecha_hora = ? WHERE usuario = 'lucia'", (antes,))
    c = login("lucia", "5678")
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible"


def test_web_qr_ilegible_en_una_foto_descarta_solo_esa_y_el_resto_forma_el_borrador(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Decisión del propietario (2026-10-09): no se tira la tanda entera por una foto borrosa."""
    red.mock.get("https://otro.test/web").respond(200, html="<html>web del puerto</html>")
    red.openrouter.return_value = _modelo_ve_qr(settings)  # el modelo ve un QR en las dos fotos
    c = login("lucia", "5678")
    r = _alta_por_foto(c, _albaran_jpeg(), qr.qr_png("https://otro.test/web"))  # solo la segunda se descifra
    [fila] = conn.execute("SELECT id FROM decas WHERE estado = 'borrador'").fetchall()
    assert r.headers["location"] == f"/decas/{fila['id']}/editar?msg=foto_qr_ilegible"
    assert conn.execute("SELECT COUNT(*) FROM fotos WHERE deca_id = ?", (fila["id"],)).fetchone()[0] == 1
    assert len(_ficheros_foto(settings)) == 1  # la descartada no se queda en disco
    assert "repítela" in c.get(f"/decas/{fila['id']}/editar?msg=foto_qr_ilegible").text.lower()


def test_web_sin_qr_marcado_salta_la_comprobacion(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    red.openrouter.return_value = _modelo_ve_qr(settings)
    c = login("lucia", "5678")
    r = c.post("/decas/nuevo/foto", data={"sin_qr": "1"},
               files=[("fotos", ("f.jpg", _albaran_jpeg(), "image/jpeg"))])
    assert r.headers["location"].endswith("/editar")
    assert conn.execute("SELECT COUNT(*) FROM decas WHERE estado = 'borrador'").fetchone()[0] == 1


def test_bot_qr_visible_pero_ilegible_pide_repetir_y_acepta_sin_qr(
    client: TestClient, conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,  # noqa: F811
    cargador: Cargador,
) -> None:
    red.openrouter.return_value = _modelo_ve_qr(settings)
    red.archivos["f1"] = _albaran_jpeg()
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": 10}]}, CHAT_LUCIA)
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    assert any("repite la foto" in x.lower() for x in red.textos())
    assert _ficheros_foto(settings) == []
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": 10}], "caption": "Sin QR"}, CHAT_LUCIA)
    assert conn.execute("SELECT COUNT(*) FROM decas WHERE estado = 'borrador'").fetchone()[0] == 1


def _modelo_lee_albaran_papel(settings: Settings, numero: str = "GPY/200002", ve_qr: bool = True) -> httpx.Response:
    return _modelo(_lectura(settings, tiene_qr=True, tiene_qr_deca=ve_qr,
                            numero_albaran={"valor": numero, "confianza": "alta"}))


@pytest.mark.deca_papel
def test_web_albaran_deca_papel_sin_url_no_pasa_ni_repitiendo_ni_con_la_casilla(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Decisión del propietario (2026-10-22): un albarán de un cargador que emite su DeCA ya lo lleva; si no se
    lee la URL, nunca se emite el nuestro (ni en el segundo intento sin comprobar el QR)."""
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings)
    c = login("lucia", "5678")
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    r = c.post("/decas/nuevo/foto", data={"sin_qr": "1"},
               files=[("fotos", ("f.jpg", _albaran_jpeg(), "image/jpeg"))])
    assert r.headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    pagina = c.get("/decas/nuevo?msg=qr_ilegible_deca_papel").text
    assert "lleva el DeCA del cargador" in pagina
    assert "Seguir sin comprobar el QR" not in pagina  # no se ofrece un escape que no vale


@pytest.mark.deca_papel
def test_web_albaran_deca_papel_sin_url_no_genera_aunque_el_modelo_no_vea_el_qr(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """El modelo no vio el QR «DeCA», pero el número de albarán (``REGEX_DECA_PAPEL``) lo delata."""
    for numero in ("GPY/200468", "gpx / 293515"):
        red.openrouter.return_value = _modelo_lee_albaran_papel(settings, numero, ve_qr=False)
        c = login("lucia", "5678")
        assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0


def test_sin_regex_un_albaran_de_esa_serie_sigue_el_flujo_normal(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Instalación nueva (``ALBARAN_DECA_PAPEL_REGEX`` vacío): ni el nº ni el QR XML apartan el albarán."""
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings, ve_qr=False)
    xml = qr.qr_png('<?xml version="1.0" encoding="UTF-8"?><alb alb="GPX/100004"/>')
    c = login("lucia", "5678")
    r = _alta_por_foto(c, xml)
    [fila] = conn.execute("SELECT id FROM decas WHERE estado = 'borrador'").fetchall()
    assert r.headers["location"] == f"/decas/{fila['id']}/editar"


@pytest.mark.deca_papel
def test_deca_papel_sin_url_no_bloquea_manda_guardar_el_papel(
    login: Callable[[str, str], TestClient], settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Decisión del propietario (2026-10-26): un conductor repitió 5 veces la foto del mismo albarán en dos horas.
    Sin QR leído no se pide repetir ni escanear: vale el albarán en papel, que se entrega en oficina."""
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings)
    c = login("lucia", "5678")
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    pagina = c.get("/decas/nuevo?msg=qr_ilegible_deca_papel").text
    assert "Guarda el albarán original y entrégalo en oficina para archivarlo como DeCA" in pagina
    assert "repite" not in pagina.lower() and 'href="/conductor/escanear"' not in pagina


@pytest.mark.deca_papel
@pytest.mark.parametrize("numero", ["GPZ/300998", "300998"])
def test_deca_papel_de_otra_serie_o_con_el_numero_mal_leido_tambien_va_a_papel(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador, numero: str,
) -> None:
    """Un nº de albarán mal leído no basta para escapar de la regla: el QR XML de abajo (el que sí descifra
    zxing) casa con ``REGEX_DECA_PAPEL`` y, ni al segundo intento, sale un DeCA nuestro."""
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings, numero, ve_qr=False)
    xml = qr.qr_png('<?xml version="1.0" encoding="UTF-8"?><alb alb="GPZ/300998" fec="26/10/2026"/>')
    c = login("lucia", "5678")
    for _ in range(2):  # el segundo intento tampoco emite el nuestro
        assert _alta_por_foto(c, xml).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0


@pytest.mark.deca_papel
def test_web_deca_papel_sin_url_en_una_tanda_queda_fuera_y_el_resto_forma_el_borrador(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    xml = qr.qr_png('<?xml version="1.0" encoding="UTF-8"?><alb alb="GPX/100004"/>')
    c = login("lucia", "5678")
    r = _alta_por_foto(c, xml, _albaran_jpeg())
    [fila] = conn.execute("SELECT id FROM decas WHERE estado = 'borrador'").fetchall()
    assert r.headers["location"] == f"/decas/{fila['id']}/editar?msg=deca_papel"
    assert conn.execute("SELECT COUNT(*) FROM fotos WHERE deca_id = ?", (fila["id"],)).fetchone()[0] == 1
    assert "entrégalo en oficina" in c.get(f"/decas/{fila['id']}/editar?msg=deca_papel").text


def _sha_rechazada(conn: sqlite3.Connection, accion: str) -> str:
    fila = conn.execute("SELECT despues_json FROM auditoria WHERE accion = ?", (accion,)).fetchone()
    return json.loads(fila["despues_json"])["fotos"][0]


@pytest.mark.deca_papel
def test_foto_rechazada_por_qr_ilegible_se_guarda_aparte_para_diagnostico(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """Un rechazo («vale el papel» o no) deja la foto en ``rechazadas/`` (no en ``fotos/``: no hay fila ni DeCA) y su
    hash en la auditoría, para ver por qué el lector no descifró el QR."""
    c = login("lucia", "5678")
    for modelo, accion, tono in ((_modelo_lee_albaran_papel(settings), "qr_ilegible_deca_papel", 200),
                                 (_modelo_ve_qr(settings), "qr_ilegible", 210)):
        red.openrouter.return_value = modelo
        foto = _albaran_jpeg(tono)
        assert _alta_por_foto(c, foto).headers["location"] == f"/decas/nuevo?msg={accion}"
        guardada = settings.rechazadas_dir / f"{_sha_rechazada(conn, accion)}.jpg"
        assert guardada.is_file() and Image.open(guardada).size == (800, 600)
    assert not list(settings.fotos_dir.rglob("*.jpg"))  # nada en fotos/: sigue sin fila ni borrador


@pytest.mark.deca_papel
def test_foto_de_album_rechazada_por_qr_ilegible_tambien_se_guarda_aparte(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, cargador: Cargador,
) -> None:
    red.openrouter.return_value = _modelo(_lectura(settings))
    borrador = captura.crear_borrador_desde_fotos(conn, settings, lucia, [_albaran_jpeg(100)]).borrador
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings)
    with pytest.raises(captura.QrIlegibleDecaPapel):
        captura.adjuntar_foto_a_borrador(conn, settings, lucia, borrador.id, _albaran_jpeg(200))
    assert (settings.rechazadas_dir / f"{_sha_rechazada(conn, 'qr_ilegible_deca_papel')}.jpg").is_file()


@pytest.mark.deca_papel
def test_si_falla_el_disco_el_rechazo_sigue_y_se_audita_sin_fotos(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """El guardado es diagnóstico: un fallo de disco no puede convertir el rechazo en un 500."""
    settings.rechazadas_dir.write_bytes(b"")  # un fichero donde debería haber carpeta: mkdir falla
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings)
    c = login("lucia", "5678")
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    fila = conn.execute("SELECT despues_json FROM auditoria WHERE accion = 'qr_ilegible_deca_papel'").fetchone()
    assert json.loads(fila["despues_json"]) == {"fotos": []}


@pytest.mark.deca_papel
def test_rechazo_deca_papel_no_abre_la_ventana_del_segundo_intento(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings, red: Red,  # noqa: F811
    lucia: Usuario, cargador: Cargador,
) -> None:
    """El rechazo de un albarán «vale el papel» no tiene escape: no debe dejar pasar sin comprobar el siguiente albarán
    (de otro cargador) que llegue en los 15 minutos."""
    c = login("lucia", "5678")
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings)
    assert _alta_por_foto(c, _albaran_jpeg()).headers["location"] == "/decas/nuevo?msg=qr_ilegible_deca_papel"
    red.openrouter.return_value = _modelo_ve_qr(settings)  # otro albarán con QR «DeCA» que no se lee
    assert _alta_por_foto(c, _albaran_jpeg(200)).headers["location"] == "/decas/nuevo?msg=qr_ilegible"
    acciones = [f["accion"] for f in conn.execute("SELECT accion FROM auditoria WHERE usuario = 'lucia'")]
    assert "qr_sin_comprobar" not in acciones


@pytest.mark.deca_papel
def test_bot_albaran_deca_papel_sin_url_no_acepta_sin_qr(
    client: TestClient, conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,  # noqa: F811
    cargador: Cargador,
) -> None:
    red.openrouter.return_value = _modelo_lee_albaran_papel(settings)
    red.archivos["f1"] = _albaran_jpeg()
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": 10}]}, CHAT_LUCIA)
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": 10}], "caption": "Sin QR"}, CHAT_LUCIA)
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    textos = [x for x in red.textos() if "entrégalo en oficina" in x]
    assert len(textos) == 2 and not any("sin qr" in x or "repite" in x.lower() for x in textos)


def test_bot_foto_de_album_con_qr_del_deca_ajeno_se_importa(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario, oficina: Usuario,  # noqa: F811
    cargador: Cargador,
) -> None:
    """Un álbum de albaranes con DeCA del cargador son varios DeCA suyos: cada foto se importa, ninguna va al
    borrador."""
    red.archivos["f1"] = qr.qr_png(URL_DECA)
    _webhook(client, {"photo": [{"file_id": "f1", "file_size": 10}], "media_group_id": "g1"}, CHAT_LUCIA)
    assert [t.url_origen for t in terceros.listar(conn)] == [URL_DECA]
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0


def test_web_fotos_mixtas_guarda_el_deca_ajeno_y_el_resto_forma_el_borrador(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
    oficina: Usuario, cargador: Cargador,
) -> None:
    c = login("lucia", "5678")
    r = _alta_por_foto(c, qr.qr_png(URL_DECA), _albaran_jpeg())
    [t] = terceros.listar(conn)
    [fila] = conn.execute("SELECT id FROM decas WHERE estado = 'borrador'").fetchall()
    assert r.headers["location"] == f"/decas/{fila['id']}/editar?msg=terceros_guardados"
    assert conn.execute("SELECT COUNT(*) FROM fotos WHERE deca_id = ?", (fila["id"],)).fetchone()[0] == 1
    assert _lecturas_de_albaran(red) == 1  # solo el albarán sin DeCA se lee
    assert t.url_origen == URL_DECA


def test_web_varias_fotos_todas_con_deca_ajeno_van_a_la_lista(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
    oficina: Usuario, cargador: Cargador,
) -> None:
    otra = "https://graneles.test/deca/def456.pdf"
    red.mock.get(otra).respond(200, content=pdf_tercero(texto=TEXTO_PDF + " 2"),
                               headers={"content-type": "application/pdf"})
    c = login("lucia", "5678")
    r = _alta_por_foto(c, qr.qr_png(URL_DECA), qr.qr_png(otra))
    assert {t.url_origen for t in terceros.listar(conn)} == {URL_DECA, otra}
    assert r.headers["location"] == "/terceros"
    assert conn.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0


def test_api_importar_foto_prueba_todas_las_url_del_albaran(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
    oficina: Usuario,
) -> None:
    """El escáner de respaldo sigue el mismo triaje que la web y el bot: un albarán con dos QR importa el
    del DeCA aunque no sea el primero, y un fallo intermedio no alerta a oficina."""
    red.mock.get("https://otro.test/albaran").respond(200, html="<html>consulta del albarán</html>")
    c = login("lucia", "5678")
    foto = _foto_con_dos_qr("https://otro.test/albaran", URL_DECA)
    r = c.post("/api/terceros/importar-foto", files={"foto": ("dos.png", foto, "image/png")})
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert [t.url_origen for t in terceros.listar(conn)] == [URL_DECA]
    assert not [f for f in _pendientes(conn) if f["tipo"] == "validacion_error"]


def test_sin_sesion_no_hay_api_ni_copia(client: TestClient) -> None:  # noqa: F811
    assert client.post("/api/terceros/importar", json={"url": URL_DECA}).status_code == 303
    assert client.get("/terceros/1/pdf").status_code == 303


def test_pdf_y_qr_del_tercero_no_se_cachean_en_el_borde(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    oficina: Usuario,
) -> None:
    """Detrás de Cloudflare, un .png sin Cache-Control se cachea por extensión y lo vería un anónimo."""
    t = terceros.importar_pdf(conn, settings, oficina, pdf_tercero(), URL_DECA).tercero
    c = login("oficina", "1234")
    for ruta in (f"/terceros/{t.id}/qr.png", f"/terceros/{t.id}/pdf"):
        r = c.get(ruta)
        assert r.status_code == 200, ruta
        assert r.headers["cache-control"] == "private, no-store", ruta


def test_copia_del_tercero_no_es_legible_por_otros_usuarios(
    conn: sqlite3.Connection, settings: Settings, oficina: Usuario,
) -> None:
    t = terceros.importar_pdf(conn, settings, oficina, pdf_tercero(), URL_DECA).tercero
    assert (settings.data_dir / t.ruta_pdf).stat().st_mode & 0o777 == 0o640


def test_otro_conductor_no_ve_el_tercero_y_oficina_asigna(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    red: Red, lucia: Usuario, oficina: Usuario,
) -> None:
    t = terceros.importar_pdf(conn, settings, oficina, pdf_tercero(), URL_DECA).tercero
    assert t.conductor_id is None
    c = login("lucia", "5678")
    assert c.get(f"/terceros/{t.id}").status_code == 404
    c = login("oficina", "1234")
    lista = c.get("/terceros")
    assert lista.status_code == 200 and "Graneles Ejemplo" in lista.text
    r = c.post(f"/terceros/{t.id}/conductor", data={"conductor_id": str(lucia.id)})
    assert r.status_code == 303
    assert terceros.obtener(conn, t.id).conductor_id == lucia.id
    asignados = [f for f in _pendientes(conn) if f["tipo"] == "asignado"]
    assert [(f["chat_id"], f["estado"]) for f in asignados] == [(CHAT_LUCIA, "enviado")]
    c = login("lucia", "5678")
    assert c.get(f"/terceros/{t.id}").status_code == 200


def test_avisos_agotados_se_ven_en_oficina(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    oficina: Usuario,
) -> None:
    ahora = iso_utc(ahora_utc())
    conn.execute("INSERT INTO notificaciones (chat_id, tipo, estado, intentos, ultimo_error, proximo_intento_en,"
                 " creado_en) VALUES ('1', 'importado', 'error', 5, 'HTTP 500', ?, ?)", (ahora, ahora))
    texto = login("oficina", "1234").get("/terceros").text
    assert "sin entregar tras 5 intentos" in texto and "HTTP 500" in texto


# ---------------------------------------------------------------- retención y esquema


def test_purga_a_13_meses_conserva_fila_y_fichero_compartido(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario,
) -> None:
    red.mock.get("https://otro.test/copia.pdf").respond(200, content=pdf_tercero())
    viejo = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    nuevo = terceros.importar_desde_url(conn, settings, lucia, "https://otro.test/copia.pdf").tercero
    assert viejo.ruta_pdf == nuevo.ruta_pdf
    conn.execute("UPDATE decas_terceros SET guardado_en = '2020-01-01T00:00:00Z' WHERE id = ?", (viejo.id,))
    assert tareas.tarea_diaria(conn, settings)["terceros_purgados"] == 1
    assert terceros.obtener(conn, viejo.id).ruta_pdf is None
    assert (settings.data_dir / (nuevo.ruta_pdf or "")).is_file()  # lo sigue usando el otro
    conn.execute("UPDATE decas_terceros SET guardado_en = '2020-01-01T00:00:00Z' WHERE id = ?", (nuevo.id,))
    tareas.tarea_diaria(conn, settings)
    assert not (settings.data_dir / (nuevo.ruta_pdf or "")).exists()
    assert conn.execute("SELECT COUNT(*) FROM decas_terceros").fetchone()[0] == 2


def test_purga_de_tercero_con_fichero_que_no_se_puede_borrar_se_reintenta(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    t = terceros.importar_desde_url(conn, settings, lucia, URL_DECA).tercero
    pdf = settings.data_dir / (t.ruta_pdf or "")
    conn.execute("UPDATE decas_terceros SET guardado_en = '2020-01-01T00:00:00Z' WHERE id = ?", (t.id,))
    unlink = Path.unlink

    def falla(self: Path, missing_ok: bool = False) -> None:
        if self == pdf:
            raise PermissionError("sin permiso")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", falla)
    with pytest.raises(PermissionError):
        tareas.tarea_diaria(conn, settings)
    assert terceros.obtener(conn, t.id).ruta_pdf == t.ruta_pdf  # la fila sigue apuntándolo
    monkeypatch.setattr(Path, "unlink", unlink)
    assert tareas.tarea_diaria(conn, settings)["terceros_purgados"] == 1
    assert not pdf.exists()


def test_qr_de_un_pdf_propio_se_lee(deca_generado: Callable[..., Deca], settings: Settings) -> None:
    d = deca_generado()
    pdf = (settings.data_dir / (d.ruta_pdf or "")).read_bytes()
    assert qr_lector.urls_en_pdf(pdf) == [f"https://deca.test/d/{d.uuid_url}.pdf"]


def test_migracion_v4_a_v5_y_ddl_igual_que_schema(tmp_path: Path) -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    for paso in dict(MIGRACIONES)[5]:
        assert isinstance(paso, str) and paso in sql  # schema.sql y la migración no divergen
    sql_v4 = sin_v6(sql[: sql.index("-- v5:")] + sql[sql.index("CREATE TABLE auditoria ("):])
    s = Settings(_env_file=None, data_dir=tmp_path / "v4", secret_key="clave-de-pruebas-suficientemente-larga")
    conn = connect(s)
    conn.executescript(f"BEGIN;\n{sql_v4}\nPRAGMA user_version = 4;\nCOMMIT;")
    migrate(conn)
    assert VERSION_ESQUEMA == 12 and conn.execute("PRAGMA user_version").fetchone()[0] == 12
    tablas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"decas_terceros", "notificaciones"} <= tablas
    migrate(conn)  # idempotente
    conn.close()


# ---------------------------------------------------------------- bombas de memoria en el lector de QR

def _pdf_con_imagen_1bit(lado: int) -> bytes:
    """PDF de unos KB con una imagen 1-bit de ``lado``² px (8600 → ~0,9 GB al decodificarla)."""
    import zlib

    raw = zlib.compress(b"\x00" * (lado * lado // 8), 9)
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /XObject << /Im0 4 0 R >> >>"
        b" /Contents 5 0 R >>",
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 1"
        b" /Filter /FlateDecode /Length %d >>\nstream\n" % (lado, lado, len(raw)) + raw + b"\nendstream",
        b"<< /Length 22 >>\nstream\nq 100 0 0 100 0 0 cm /Im0 Do Q\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offs:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def test_pdf_bomba_no_se_decodifica(monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _pdf_con_imagen_1bit(8600)
    assert len(pdf) < 20_000
    analizadas: list[tuple[int, int]] = []
    original = qr_lector.urls_en_imagen
    monkeypatch.setattr(qr_lector, "urls_en_imagen", lambda img: analizadas.append(img.size) or original(img))
    assert qr_lector.urls_en_pdf(pdf) == []
    assert analizadas == []  # la imagen enorme se descarta por /Width·/Height, sin decodificarla
    assert qr_lector.urls_en_pdf(_pdf_con_imagen_1bit(800)) == [] and analizadas == [(800, 800)]


def test_foto_bomba_no_revienta() -> None:
    buf = io.BytesIO()
    Image.new("1", (20000, 20000)).save(buf, format="PNG")  # 400 Mpx en unos KB
    assert len(buf.getvalue()) < 200_000
    assert qr_lector.urls_en_foto(buf.getvalue()) == []


def test_foto_grande_de_movil_con_qr_se_lee() -> None:
    """12 Mpx con el QR ocupando una parte: se reduce a 2000 px y el QR se sigue leyendo."""
    url = "https://graneles.test/deca/abc123.pdf"
    lienzo = Image.new("RGB", (4000, 3000), "white")
    lienzo.paste(Image.open(io.BytesIO(qr.qr_png(url))).convert("RGB").resize((1400, 1400)), (1300, 800))
    buf = io.BytesIO()
    lienzo.save(buf, format="JPEG", quality=90)
    assert qr_lector.urls_en_foto(buf.getvalue()) == [url]


def test_qr_pequeno_que_se_pierde_al_reducir_se_lee_a_resolucion_completa() -> None:
    """El QR «DeCA» de algunos cargadores es pequeño y denso: a 2000 px no quedan módulos, a resolución completa sí."""
    url = "https://sede.graneles.test/deca/verificar?id=GPX100004&h=" + "0123456789abcdef" * 4
    pequeno = Image.open(io.BytesIO(qr.qr_png(url))).convert("RGB")
    pequeno = pequeno.resize((pequeno.width * 2 // 10, pequeno.height * 2 // 10), Image.NEAREST)  # 2 px/módulo
    lienzo = Image.new("RGB", (4400, 3300), "white")
    lienzo.paste(pequeno, (1900, 300))  # cerca de un corte entre teselas
    buf = io.BytesIO()
    lienzo.save(buf, format="JPEG", quality=92)
    reducida = lienzo.copy()
    reducida.thumbnail((2000, 2000))
    assert qr_lector.urls_en_imagen(reducida) == []  # sin el segundo intento no se leería
    assert qr_lector.urls_en_foto(buf.getvalue()) == [url]


@pytest.mark.parametrize("ip", [
    "::127.0.0.1", "::a9fe:a9fe", "64:ff9b::a9fe:a9fe", "64:ff9b::7f00:1", "64:ff9b:1::a00:1",
    "::ffff:127.0.0.1", "2002:7f00:1::", "2001:0:4136:e378:8000:63bf:3fff:fdd2",
])
def test_ipv6_con_ipv4_dentro_se_rechaza(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    """IPv6 que ``is_global`` daba por públicas y que, con NAT64 o rutas ::/96, llegan a la red interna."""
    monkeypatch.setattr(terceros, "_direcciones", lambda host: [ip])
    with pytest.raises(terceros.DescargaFallida, match="red privada"):
        terceros.comprobar_url("https://raro.test/deca.pdf")


def test_ipv6_publica_normal_se_acepta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terceros, "_direcciones", lambda host: ["2a01:4f9:c010:1234::1"])
    terceros.comprobar_url("https://v6publica.test/deca.pdf")


def test_servidor_que_gotea_se_corta_por_plazo_total(
    monkeypatch: pytest.MonkeyPatch, settings: Settings,
) -> None:
    """Cada lectura llega antes del timeout de httpx, pero la descarga entera no puede eternizarse."""
    import time

    monkeypatch.setattr(terceros, "PLAZO_TOTAL_DESCARGA_S", 0.3)

    def goteo() -> Iterator[bytes]:
        yield b"%PDF-1.4\n"
        for _ in range(20):
            time.sleep(0.05)
            yield b"x"

    with respx.mock() as mock:
        mock.get(URL_DECA).mock(return_value=httpx.Response(200, stream=goteo()))
        inicio = time.monotonic()
        with pytest.raises(terceros.DescargaFallida, match="tiempo agotado"):
            terceros.descargar_pdf(URL_DECA, settings)
        assert time.monotonic() - inicio < 0.8


def test_bot_pdf_con_qr_http_no_lo_toma_como_url_original(
    client: TestClient, conn: sqlite3.Connection, red: Red, lucia: Usuario,  # noqa: F811
) -> None:
    """El QR que se enseña en inspección tiene que ser https; uno http no se guarda como origen."""
    red.archivos["doc1"] = pdf_tercero(qr_url="http://graneles.test/deca/abc123.pdf")
    _webhook(client, {"document": {"file_id": "doc1", "mime_type": "application/pdf",
                                   "file_size": len(red.archivos["doc1"])}}, CHAT_LUCIA)
    [t] = terceros.listar(conn)
    assert t.url_origen is None


def test_429_no_gasta_intentos_ni_sigue_con_el_lote(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    for _ in range(3):
        deca_generado()
    ahora = ahora_utc()
    with respx.mock() as mock:
        ruta = mock.post(url__startswith=API).respond(429, json={
            "ok": False, "error_code": 429, "description": "Too Many Requests: retry after 37",
            "parameters": {"retry_after": 37}})
        r = telegram.procesar_cola(conn, settings, ahora)
    assert ruta.call_count == 1  # el primer 429 para el lote
    filas = _pendientes(conn)
    assert len(filas) >= 3 and r["reintentar"] == len(filas)
    assert {(f["estado"], f["intentos"]) for f in filas} == {("pendiente", 0)}
    assert {f["proximo_intento_en"] for f in filas} == {iso_utc(ahora + timedelta(seconds=37))}


def test_reserva_caducada_no_pisa_lo_que_hizo_otro_proceso(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca],
) -> None:
    """El proceso lento marca tarde una fila que otro ya envió: no la devuelve a pendiente ni la cuenta."""
    deca_generado()
    ahora = ahora_utc()
    [lenta] = notificaciones.reservar(conn, ahora, limite=1)
    conn.execute("UPDATE notificaciones SET estado = 'enviado' WHERE id = ?", (lenta["id"],))  # lo hizo el otro
    notificaciones.marcar_fallida(conn, lenta, "timeout", ahora)
    notificaciones.marcar_enviada(conn, lenta["id"], ahora)
    fila = conn.execute("SELECT estado, intentos FROM notificaciones WHERE id = ?", (lenta["id"],)).fetchone()
    assert (fila["estado"], fila["intentos"]) == ("enviado", 0)


def test_importacion_simultanea_de_la_misma_url_no_revienta(
    conn: sqlite3.Connection, settings: Settings, red: Red, lucia: Usuario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dos toques seguidos: la 2.ª importación guarda mientras la 1.ª lee con el modelo."""
    leer = terceros.leer_deca_tercero
    otra = connect(settings)

    def leer_y_que_se_adelante_el_otro(*args: Any, **kwargs: Any) -> LecturaTercero:
        monkeypatch.setattr(terceros, "leer_deca_tercero", leer)  # el otro no vuelve a entrar aquí
        terceros.importar_pdf(otra, settings, lucia, pdf_tercero(), URL_DECA)
        return leer(*args, **kwargs)

    monkeypatch.setattr(terceros, "leer_deca_tercero", leer_y_que_se_adelante_el_otro)
    res = terceros.importar_pdf(conn, settings, lucia, pdf_tercero(), URL_DECA)
    otra.close()
    assert not res.nuevo
    [t] = terceros.listar(conn)
    assert res.tercero.id == t.id and (settings.data_dir / (t.ruta_pdf or "")).is_file()


@pytest.mark.parametrize("url", [
    "https://[x/a.pdf", "https://pdf.ejemplo.com:abc/x.pdf",
    # httpx rechaza lo que urlsplit acepta: caracteres de control, IDNA inválido (de un QR ajeno)
    "https://pdf.ejemplo.com/a\tb.pdf", "https://pdf.ejemplo.com/a\x7fb.pdf", "https://pdf.ejem​plo.com/x.pdf",
    "https://xn--a.com/x.pdf",
])
def test_url_malformada_es_descarga_fallida(settings: Settings, url: str) -> None:
    """Una URL rota (de un QR ajeno o tecleada) es un fallo de descarga controlado, no un 500."""
    with pytest.raises(terceros.DescargaFallida, match="no es válida"):
        terceros.descargar_pdf(url, settings)


def test_redireccion_a_url_malformada_es_descarga_fallida(settings: Settings) -> None:
    with respx.mock() as mock:
        mock.get(URL_DECA).respond(302, headers={"location": "https://[roto/x"})
        with pytest.raises(terceros.DescargaFallida, match="no es válida"):
            terceros.descargar_pdf(URL_DECA, settings)


class _Obj(dict):  # type: ignore[type-arg]
    def get_object(self) -> _Obj:
        return self


@pytest.mark.parametrize("clave", [["/Fm0", "/Im1"], ("/Fm0", "/Im1")])
def test_pixeles_de_una_imagen_dentro_de_un_formulario(clave: list[str] | tuple[str, ...]) -> None:
    """pypdf da la clave de una imagen anidada como lista de nombres (no tupla): antes ``_pixeles`` la tomaba por
    un nombre suelto y fallaba al buscarla."""
    imagen = _Obj({"/Width": 40, "/Height": 30})
    formulario = _Obj({"/Resources": {"/XObject": {"/Im1": imagen}}})
    pagina = {"/Resources": {"/XObject": {"/Fm0": formulario}}}
    assert qr_lector._pixeles(pagina, clave) == 1200
    assert qr_lector._pixeles({"/Resources": {"/XObject": {"/Im1": imagen}}}, "/Im1") == 1200

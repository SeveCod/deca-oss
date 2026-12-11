"""Bot de Telegram: webhook, vinculación, /hoy por rol, avisos al generar/modificar/anular,
Telegram desactivado, errores de la Bot API y migración v2 → v3. La red la intercepta respx."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from conftest import sin_v6
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.db import SCHEMA_PATH, VERSION_ESQUEMA, connect, migrate
from deca.models import Cargador, Deca, DecaForm, Usuario, Vehiculo
from deca.services import decas, fichas, notificaciones, telegram
from deca.web.app import create_app
from deca.web.routes_decas import hoy_madrid

TOKEN = "123456:TOKEN-de-pruebas"
SECRETO = "secreto-del-webhook-de-pruebas-0123456789"
API = f"https://api.telegram.org/bot{TOKEN}"
CHAT_OFICINA = "1001"
CHAT_LUCIA = "2001"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"telegram_bot_token": TOKEN, "telegram_webhook_secret": SECRETO,
                                       "telegram_bot_username": "EjemploDecaBot"})


@pytest.fixture
def oficina(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Oficina Ejemplo", usuario="oficina", pin="1234", rol="oficina")


@pytest.fixture
def lucia(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Lucía Ejemplo", usuario="lucia", pin="5678", rol="conductor")


@pytest.fixture
def celia(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Celia Ejemplo", usuario="celia", pin="5678", rol="conductor")


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    """Bot API simulada: todo responde ``ok: true``; cualquier otra URL de red falla el test."""
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        for metodo in ("sendMessage", "sendDocument", "sendPhoto", "setWebhook", "getWebhookInfo"):
            mock.post(f"/{metodo}", name=metodo).respond(json={"ok": True, "result": {}})
        yield mock


def _update(chat_id: str | int, texto: str, tipo: str = "private") -> dict[str, Any]:
    return {"update_id": 1, "message": {"message_id": 7, "chat": {"id": int(chat_id), "type": tipo},
                                        "text": texto}}


def _webhook(c: TestClient, update: dict[str, Any], secreto: str = SECRETO,
             cabecera: str | None = SECRETO) -> httpx.Response:
    headers = {"X-Telegram-Bot-Api-Secret-Token": cabecera} if cabecera is not None else {}
    return c.post(f"/telegram/webhook/{secreto}", json=update, headers=headers)


def _form_http(cargador_id: int, fecha: str, **extra: Any) -> dict[str, Any]:
    datos: dict[str, Any] = {
        "cargador_id": str(cargador_id), "fecha_transporte": fecha, "matricula_tractora": "1234KLM",
        "matricula_semirremolque": "R9876BCD", "autorizacion_especial": "", "observaciones": "",
        "envio_origen": ["Puerto de Vigo"], "envio_destino": ["O Porriño"],
        "envio_naturaleza": ["Bobinas de acero"], "envio_peso_kg": ["24500"],
        "envio_magnitud_alternativa": [""], "envio_foto_id": [""],
    }
    datos.update(extra)
    return datos


def _generar_http(c: TestClient, cargador: Cargador, fecha: str, conductor: Usuario | None) -> int:
    r = c.post("/decas/nuevo/manual")
    assert r.status_code == 303
    deca_id = int(re.search(r"/decas/(\d+)", r.headers["location"]).group(1))  # type: ignore[union-attr]
    extra = {"conductor_id": str(conductor.id)} if conductor else {}
    r = c.post(f"/decas/{deca_id}/generar", data=_form_http(cargador.id, fecha, **extra))
    assert r.status_code == 303 and "msg=generado" in r.headers["location"], r.text
    return deca_id


def _campo(peticion: httpx.Request, nombre: str) -> str | None:
    """Valor de un campo de texto de una petición multipart o urlencoded."""
    cuerpo = peticion.content.decode("latin-1")
    m = re.search(rf'name="{nombre}"\r\n\r\n(.*?)\r\n--', cuerpo, re.DOTALL)
    if m:
        return m.group(1).encode("latin-1").decode("utf-8")
    from urllib.parse import parse_qs
    valores = parse_qs(peticion.content.decode("utf-8")).get(nombre)
    return valores[0] if valores else None


def _auditoria(conn: sqlite3.Connection, accion: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM auditoria WHERE accion = ? ORDER BY id", (accion,)).fetchall()


def _deca_hoy(conn: sqlite3.Connection, settings: Settings, hacer_form: Callable[..., DecaForm],
              usuario: Usuario, conductor: Usuario | None) -> Deca:
    form = hacer_form(fecha_transporte=hoy_madrid(settings), conductor_id=conductor.id if conductor else None)
    borrador = decas.crear_borrador(conn, form, usuario, settings)
    return decas.generar(conn, settings, borrador.id, usuario)


# ---------------------------------------------------------------- webhook: acceso


def test_webhook_secreto_o_cabecera_incorrectos_404_sin_llamadas(
    client: TestClient, api: respx.MockRouter, lucia: Usuario,  # noqa: F811
) -> None:
    update = _update(CHAT_LUCIA, f"/start {lucia.telegram_codigo}")
    assert _webhook(client, update, secreto="otro").status_code == 404
    assert _webhook(client, update, cabecera="otro").status_code == 404
    assert _webhook(client, update, cabecera=None).status_code == 404
    assert api.calls.call_count == 0


def test_webhook_desactivado_404(settings: Settings, conn: sqlite3.Connection, lucia: Usuario) -> None:
    sin_token = settings.model_copy(update={"telegram_bot_token": ""})
    with respx.mock(assert_all_called=False) as mock, \
            TestClient(create_app(sin_token), base_url="https://testserver") as c:
        mock.route(host="api.telegram.org").respond(json={"ok": True})
        assert _webhook(c, _update(CHAT_LUCIA, f"/start {lucia.telegram_codigo}")).status_code == 404
        assert mock.calls.call_count == 0




# ---------------------------------------------------------------- vinculación


def test_codigo_al_crear_usuario(lucia: Usuario) -> None:
    codigo = lucia.telegram_codigo
    assert codigo and len(codigo) == 6 and re.fullmatch(r"[A-Z2-9]{6}", codigo)
    assert not set(codigo) & set("0O1I")


def test_start_codigo_vincula_y_responde(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
) -> None:
    codigo = lucia.telegram_codigo
    assert codigo
    r = _webhook(client, _update(CHAT_LUCIA, f"/start {codigo.lower()}"))  # sin distinguir mayúsculas
    assert r.status_code == 200 and r.json() == {"ok": True}

    u = fichas.obtener_usuario(conn, lucia.id)
    assert u.telegram_chat_id == CHAT_LUCIA
    assert u.telegram_codigo and u.telegram_codigo != codigo  # el código usado deja de valer
    peticion = api["sendMessage"].calls.last.request
    assert _campo(peticion, "chat_id") == CHAT_LUCIA
    assert "Vinculado como Lucía Ejemplo (conductor)" in (_campo(peticion, "text") or "")

    # El código antiguo ya no vincula otro chat
    _webhook(client, _update("9999", f"/start {codigo}"))
    assert fichas.obtener_usuario(conn, lucia.id).telegram_chat_id == CHAT_LUCIA
    assert fichas.usuario_por_chat_telegram(conn, "9999") is None


@pytest.mark.parametrize("texto", ["/start", "/start ZZZZZZ", "/start@EjemploDecaBot"])
def test_start_mal_da_instrucciones_y_no_vincula(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario, texto: str,  # noqa: F811
) -> None:
    _webhook(client, _update(CHAT_LUCIA, texto))
    assert fichas.obtener_usuario(conn, lucia.id).telegram_chat_id is None
    assert "/start CODIGO" in (_campo(api["sendMessage"].calls.last.request, "text") or "")


def test_grupos_se_ignoran(client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection,  # noqa: F811
                           lucia: Usuario) -> None:
    _webhook(client, _update("-500", f"/start {lucia.telegram_codigo}", tipo="group"))
    assert fichas.obtener_usuario(conn, lucia.id).telegram_chat_id is None
    assert api.calls.call_count == 0


def test_texto_libre_da_ayuda(client: TestClient, api: respx.MockRouter) -> None:  # noqa: F811
    _webhook(client, _update("42", "hola"))
    texto = _campo(api["sendMessage"].calls.last.request, "text") or ""
    assert "/start" in texto and "/hoy" in texto


def test_ficha_desvincular_solo_oficina(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection,  # noqa: F811
    oficina: Usuario, lucia: Usuario,
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    c = login("lucia", "5678")
    assert c.post(f"/usuarios/{lucia.id}/telegram/desvincular").status_code == 403
    r = c.get("/mi-telegram")
    assert r.status_code == 200
    codigo = fichas.obtener_usuario(conn, lucia.id).telegram_codigo
    assert f"/start {codigo}" in r.text and "t.me/EjemploDecaBot" in r.text
    c.post("/logout")

    c = login("oficina", "1234")
    r = c.get(f"/usuarios/{lucia.id}/editar")
    assert f"Telegram: vinculado (chat {CHAT_LUCIA})" in r.text
    r = c.post(f"/usuarios/{lucia.id}/telegram/desvincular")
    assert r.status_code == 303
    u = fichas.obtener_usuario(conn, lucia.id)
    assert u.telegram_chat_id is None and u.telegram_codigo != codigo
    r = c.get(f"/usuarios/{lucia.id}/editar")
    assert f"/start {u.telegram_codigo}" in r.text
    assert "Vincular Telegram" in r.text  # enlace de la cabecera (oficina sin chat)


# ---------------------------------------------------------------- /hoy


def test_hoy_por_rol(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    hacer_form: Callable[..., DecaForm], oficina: Usuario, lucia: Usuario, celia: Usuario,
) -> None:
    del_lucia = _deca_hoy(conn, settings, hacer_form, oficina, lucia)
    del_celia = _deca_hoy(conn, settings, hacer_form, oficina, celia)
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    fichas.vincular_telegram(conn, oficina.id, CHAT_OFICINA)

    _webhook(client, _update(CHAT_LUCIA, "/hoy"))
    texto = _campo(api["sendMessage"].calls.last.request, "text") or ""
    assert del_lucia.numero in texto and del_celia.numero not in texto
    assert f"/d/{del_lucia.uuid_url}.pdf" in texto

    _webhook(client, _update(CHAT_OFICINA, "/hoy"))
    texto = _campo(api["sendMessage"].calls.last.request, "text") or ""
    assert del_lucia.numero in texto and del_celia.numero in texto

    _webhook(client, _update("777", "/hoy"))  # chat no vinculado
    texto = _campo(api["sendMessage"].calls.last.request, "text") or ""
    assert del_lucia.numero not in texto and del_celia.numero not in texto and "/start CODIGO" in texto


def test_hoy_orden_cronologico_el_ultimo_abajo(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    hacer_form: Callable[..., DecaForm], oficina: Usuario, lucia: Usuario,
) -> None:
    primero = _deca_hoy(conn, settings, hacer_form, oficina, lucia)
    segundo = _deca_hoy(conn, settings, hacer_form, oficina, lucia)
    fichas.vincular_telegram(conn, oficina.id, CHAT_OFICINA)

    _webhook(client, _update(CHAT_OFICINA, "/hoy"))
    texto = _campo(api["sendMessage"].calls.last.request, "text") or ""
    assert texto.index(primero.numero) < texto.index(segundo.numero)


def test_hoy_sin_decas(client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection,  # noqa: F811
                       lucia: Usuario) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    _webhook(client, _update(CHAT_LUCIA, "/hoy"))
    assert "No hay DeCA para hoy" in (_campo(api["sendMessage"].calls.last.request, "text") or "")


# ---------------------------------------------------------------- avisos al generar, modificar y anular


def test_generar_envia_pdf_a_conductor_y_oficina(
    login: Callable[[str, str], TestClient], api: respx.MockRouter,  # noqa: F811
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador, vehiculo: Vehiculo,
    oficina: Usuario, lucia: Usuario, celia: Usuario,
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    fichas.vincular_telegram(conn, oficina.id, CHAT_OFICINA)
    c = login("oficina", "1234")
    hoy = hoy_madrid(settings).isoformat()

    deca_id = _generar_http(c, cargador, hoy, lucia)
    deca = decas.obtener(conn, deca_id)[0]
    envios = api["sendDocument"].calls
    assert [_campo(x.request, "chat_id") for x in envios] == [CHAT_LUCIA, CHAT_OFICINA]
    for llamada in envios:
        cuerpo = llamada.request.content
        assert b"%PDF" in cuerpo
        assert f'filename="deca-{deca.numero}-v1.pdf"'.encode() in cuerpo
        caption = _campo(llamada.request, "caption") or ""
        assert f"DeCA {deca.numero} v1" in caption and "Conservas Ejemplo" in caption
        assert "Puerto de Vigo → O Porriño" in caption and "1234KLM" in caption
        assert f"/d/{deca.uuid_url}.pdf" in caption
    assert api["sendPhoto"].call_count == 2
    lineas = _auditoria(conn, "telegram_enviado")  # una línea por chat (cola de avisos)
    assert {(x["usuario"], x["deca_id"]) for x in lineas} == {("sistema", deca_id)}
    assert [json.loads(x["despues_json"])["chat_id"] for x in lineas] == [CHAT_LUCIA, CHAT_OFICINA]

    # Conductor sin chat: solo le llega a oficina
    api.reset()
    _generar_http(c, cargador, hoy, celia)
    assert [_campo(x.request, "chat_id") for x in api["sendDocument"].calls] == [CHAT_OFICINA]


def test_modificar_y_anular_avisan_con_motivo(
    login: Callable[[str, str], TestClient], api: respx.MockRouter,  # noqa: F811
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador, vehiculo: Vehiculo,
    oficina: Usuario, lucia: Usuario,
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    c = login("oficina", "1234")
    deca_id = _generar_http(c, cargador, hoy_madrid(settings).isoformat(), lucia)

    api.reset()
    datos = _form_http(cargador.id, hoy_madrid(settings).isoformat(), conductor_id=str(lucia.id),
                       motivo="Peso corregido", envio_peso_kg=["23000"])
    r = c.post(f"/decas/{deca_id}/modificar", data=datos)
    assert r.status_code == 303, r.text
    nuevo_id = int(re.search(r"/decas/(\d+)", r.headers["location"]).group(1))  # type: ignore[union-attr]
    caption = _campo(api["sendDocument"].calls.last.request, "caption") or ""
    assert caption.startswith("<b>SUSTITUYE a ") and "v1</b> — motivo: Peso corregido" in caption
    assert "v2" in caption and "Modificado" in caption
    assert "23.000 kg" in caption
    assert api["sendPhoto"].call_count == 1

    api.reset()
    assert c.post(f"/decas/{nuevo_id}/anular", data={"motivo": "Viaje cancelado"}).status_code == 303
    caption = _campo(api["sendDocument"].calls.last.request, "caption") or ""
    assert caption.startswith("<b>ANULADO</b> — motivo: Viaje cancelado")
    assert api["sendPhoto"].call_count == 0  # sin QR de un DeCA anulado


def test_telegram_desactivado_no_llama(
    settings: Settings, conn: sqlite3.Connection, cargador: Cargador, vehiculo: Vehiculo,
    oficina: Usuario, lucia: Usuario,
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    sin_token = settings.model_copy(update={"telegram_bot_token": "", "telegram_webhook_secret": ""})
    with respx.mock(assert_all_called=False) as mock, \
            TestClient(create_app(sin_token), base_url="https://testserver", follow_redirects=False) as c:
        mock.route(host="api.telegram.org").respond(json={"ok": True})
        assert c.post("/login", data={"usuario": "oficina", "pin": "1234"}).status_code == 303
        _generar_http(c, cargador, hoy_madrid(settings).isoformat(), lucia)
        assert mock.calls.call_count == 0
    assert _auditoria(conn, "telegram_enviado") == [] and _auditoria(conn, "telegram_error") == []
    assert conn.execute("SELECT COUNT(*) FROM notificaciones").fetchone()[0] == 0  # sin Telegram no se encola
    assert telegram.procesar_cola(conn, sin_token) == {"enviadas": 0, "reintentar": 0, "agotadas": 0}


def test_error_500_de_telegram_se_audita_y_el_deca_sigue(
    login: Callable[[str, str], TestClient], conn: sqlite3.Connection,  # noqa: F811
    settings: Settings, cargador: Cargador, vehiculo: Vehiculo, oficina: Usuario, lucia: Usuario,
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    c = login("oficina", "1234")
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.post("/sendDocument").respond(500, json={"ok": False, "error_code": 500, "description": "Internal"})
        foto = mock.post("/sendPhoto").respond(json={"ok": True, "result": {}})
        deca_id = _generar_http(c, cargador, hoy_madrid(settings).isoformat(), lucia)
    assert foto.call_count == 0
    assert decas.obtener(conn, deca_id)[0].estado == "generado"
    errores = _auditoria(conn, "telegram_error")
    assert len(errores) == 1 and errores[0]["usuario"] == "sistema"
    detalle = json.loads(errores[0]["despues_json"])
    assert detalle["chat_id"] == CHAT_LUCIA and "500" in detalle["error"] and TOKEN not in detalle["error"]
    assert _auditoria(conn, "telegram_enviado") == []


def test_error_de_red_no_loguea_el_token(
    settings: Settings, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with respx.mock(base_url=API) as mock:
        mock.post("/sendMessage").mock(side_effect=httpx.ConnectError(f"sin red hacia {API}/sendMessage"))
        assert telegram.enviar_mensaje(settings, "1", "hola") is False
    assert "sendMessage" in caplog.text and TOKEN not in caplog.text


def test_filtro_redacta_token_en_log_de_httpx(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="httpx")
    logging.getLogger("httpx").info('HTTP Request: POST %s "HTTP/1.1 200 OK"', f"{API}/sendMessage")
    assert TOKEN not in caplog.text and "/bot***/sendMessage" in caplog.text


def test_recortar_caption() -> None:
    largo = "<b>DeCA</b>\n" + "a &amp; b " * 200
    corto = telegram.recortar_caption(largo)
    assert len(corto) <= telegram.LIMITE_CAPTION and corto.endswith("…")
    assert not re.search(r"&[#A-Za-z0-9]*…$", corto)
    assert telegram.recortar_caption("breve") == "breve"


def test_destinatarios_sin_duplicados(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca], oficina: Usuario,
) -> None:
    """Un usuario de oficina asignado como conductor no recibe dos veces (DeCA anteriores a exigir el rol)."""
    fichas.vincular_telegram(conn, oficina.id, CHAT_OFICINA)
    d = deca_generado()
    conn.execute("UPDATE decas SET conductor_id = ? WHERE id = ?", (oficina.id, d.id))
    d = decas.obtener(conn, d.id)[0]
    assert notificaciones.destinatarios(conn, settings, d.conductor_id) == [(oficina.id, CHAT_OFICINA)]


# ---------------------------------------------------------------- migración v2 → v3


def test_migracion_v2_a_v3(tmp_path: Path) -> None:
    sql = sin_v6(SCHEMA_PATH.read_text(encoding="utf-8"))
    sql_v2 = re.sub(r",\n\s*-- v3:[^\n]*\n\s*telegram_chat_id TEXT, telegram_codigo TEXT\);", ");", sql)
    sql_v2 = re.sub(r",\n\s*-- v4:[^\n]*\n\s*telegram_media_group TEXT\);", ");", sql_v2)
    assert "telegram" not in sql_v2
    s = Settings(_env_file=None, data_dir=tmp_path / "v2", secret_key="clave-de-pruebas-suficientemente-larga")
    conn = connect(s)
    conn.executescript(f"BEGIN;\n{sql_v2}\nPRAGMA user_version = 2;\nCOMMIT;")
    conn.execute("INSERT INTO usuarios (nombre, usuario, pin_hash, rol, creado_en)"
                 " VALUES ('Oficina', 'oficina', 'x', 'oficina', '2026-09-30T00:00:00Z')")

    migrate(conn)
    assert VERSION_ESQUEMA >= 3
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    u = fichas.obtener_usuario_por_login(conn, "oficina")
    assert u is not None and u.telegram_chat_id is None and u.telegram_codigo is None
    codigo = fichas.obtener_o_crear_codigo_telegram(conn, u.id)
    assert re.fullmatch(r"[A-Z2-9]{6}", codigo)
    assert fichas.obtener_o_crear_codigo_telegram(conn, u.id) == codigo  # estable hasta usarlo
    migrate(conn)  # idempotente
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    conn.close()


# ---------------------------------------------------------------- CLI


def test_cli_telegram_webhook_registra_y_redacta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    from deca.__main__ import main

    monkeypatch.chdir(tmp_path)  # sin .env del repo
    for k, v in {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_WEBHOOK_SECRET": SECRETO,
                 "BASE_URL": "https://deca.test", "DATA_DIR": str(tmp_path / "data")}.items():
        monkeypatch.setenv(k, v)
    caplog.set_level(logging.INFO)
    with respx.mock(base_url=API) as mock:
        alta = mock.post("/setWebhook").respond(json={"ok": True, "result": True})
        mock.post("/getWebhookInfo").respond(json={"ok": True, "result": {
            "url": f"https://deca.test/telegram/webhook/{SECRETO}", "pending_update_count": 0}})
        assert main(["telegram-webhook"]) == 0
    peticion = alta.calls.last.request
    assert _campo(peticion, "url") == f"https://deca.test/telegram/webhook/{SECRETO}"
    assert _campo(peticion, "secret_token") == SECRETO
    assert "webhook/***" in caplog.text and SECRETO not in caplog.text and TOKEN not in caplog.text


def test_recortar_caption_nunca_deja_etiquetas_abiertas() -> None:
    """Barrido: el corte cae en cada posición del enlace final y de un <b> previo."""
    enlace = '<a href="https://deca.test/terceros/7">Ver en la app</a>'
    for relleno in range(900, 1100):
        texto = "<b>Título</b>\n" + "x" * relleno + "\n<b>negrita</b> " + enlace
        r = telegram.recortar_caption(texto)
        assert len(r) <= telegram.LIMITE_CAPTION, relleno
        for tag in ("a", "b"):
            assert len(re.findall(rf"<{tag}[ >]", r)) == r.count(f"</{tag}>"), (relleno, r[-80:])
        assert not re.search(r"<[^>]*$", r) and "&" not in r[-6:]


@pytest.mark.parametrize("kg, texto", [(24500, "24.500 kg"), (1234.5, "1.234,5 kg"), (0.4, "0,4 kg"), (7, "7 kg")])
def test_peso_del_aviso_igual_que_el_del_pdf(kg: float, texto: str) -> None:
    from deca.models import Envio

    env = Envio(id=1, deca_id=1, orden=1, origen="A", destino="B", naturaleza="N", peso_kg=kg)
    assert texto in telegram._linea_envio(env)


# ---------------------------------------------------------------- /pin: recuperar el PIN


def test_pin_desde_chat_vinculado_da_pin_nuevo_y_cierra_sesiones(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    assert client.post("/login", data={"usuario": "lucia", "pin": "5678"}).status_code == 303
    assert client.get("/conductor").status_code == 200  # sesión abierta antes del /pin

    with caplog.at_level("INFO"):
        _webhook(client, _update(CHAT_LUCIA, "/pin"))

    texto = _campo(api["sendMessage"].calls.last.request, "text") or ""
    pin = re.search(r"<code>(\d{6})</code>", texto).group(1)  # type: ignore[union-attr]
    assert pin not in caplog.text  # el PIN nunca va al log
    assert client.get("/conductor").status_code == 303  # la sesión anterior queda cerrada
    assert client.post("/login", data={"usuario": "lucia", "pin": "5678"}).status_code != 303
    assert client.post("/login", data={"usuario": "lucia", "pin": pin}).status_code == 303
    assert len(_auditoria(conn, "restablecer_pin_telegram")) == 1


def test_pin_sin_vincular_no_cambia_nada(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
) -> None:
    antes = fichas.obtener_usuario(conn, lucia.id).pin_hash
    _webhook(client, _update("9999", "/pin"))
    assert "/start CODIGO" in (_campo(api["sendMessage"].calls.last.request, "text") or "")
    assert fichas.obtener_usuario(conn, lucia.id).pin_hash == antes
    assert not _auditoria(conn, "restablecer_pin_telegram")


def test_pin_en_grupo_se_ignora(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
) -> None:
    fichas.vincular_telegram(conn, lucia.id, CHAT_LUCIA)
    _webhook(client, _update("-500", "/pin", tipo="group"))
    assert api.calls.call_count == 0 and not _auditoria(conn, "restablecer_pin_telegram")


# ---------------------------------------------------------------- límite de intentos de /start

def test_start_fallido_se_limita_por_chat(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
) -> None:
    """El código de vinculación (6 caracteres) no se puede probar por fuerza bruta desde un chat."""
    for _ in range(telegram.MAX_START_FALLIDOS_CHAT):
        _webhook(client, _update(CHAT_LUCIA, "/start ZZZZZZ"))
    _webhook(client, _update(CHAT_LUCIA, f"/start {lucia.telegram_codigo}"))
    assert fichas.obtener_usuario(conn, lucia.id).telegram_chat_id is None
    assert "Demasiados intentos" in (_campo(api["sendMessage"].calls.last.request, "text") or "")


def test_start_fallido_se_limita_en_total_y_se_libera_con_el_tiempo(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repartir los intentos entre muchos chats tampoco sirve; pasada la ventana, se vuelve a poder."""
    reloj = [1000.0]
    monkeypatch.setattr(telegram.time, "monotonic", lambda: reloj[0])
    for i in range(telegram.MAX_START_FALLIDOS_TOTAL):
        _webhook(client, _update(str(70000 + i), "/start ZZZZZZ"))
    _webhook(client, _update(CHAT_LUCIA, f"/start {lucia.telegram_codigo}"))
    assert fichas.obtener_usuario(conn, lucia.id).telegram_chat_id is None
    reloj[0] += telegram.VENTANA_START_S + 1
    _webhook(client, _update(CHAT_LUCIA, f"/start {lucia.telegram_codigo}"))
    assert fichas.obtener_usuario(conn, lucia.id).telegram_chat_id == CHAT_LUCIA


def test_vincular_por_start_queda_en_la_auditoria_sin_el_codigo(
    client: TestClient, api: respx.MockRouter, conn: sqlite3.Connection, lucia: Usuario,  # noqa: F811
) -> None:
    codigo = lucia.telegram_codigo
    assert codigo
    _webhook(client, _update(CHAT_LUCIA, f"/start {codigo}"))
    filas = _auditoria(conn, "vincular_telegram_usuarios")
    assert len(filas) == 1 and filas[0]["usuario"] == "lucia"
    assert json.loads(filas[0]["despues_json"])["telegram_chat_id"] == CHAT_LUCIA
    assert codigo not in (filas[0]["antes_json"] or "") + filas[0]["despues_json"]


def test_linea_de_envio_muestra_la_cantidad_como_el_pdf() -> None:
    """Peso 0 con magnitud alternativa: el PDF pone la magnitud; el aviso del bot decía «0 kg»."""
    from deca.models import Envio
    from deca.services import pdf

    env = Envio(id=1, deca_id=1, orden=1, origen="A", destino="B", naturaleza="Palés vacíos", peso_kg=0,
                magnitud_alternativa="2 palés")
    assert pdf.cantidad(env) == "2 palés"
    assert "2 palés" in telegram._linea_envio(env) and "0 kg" not in telegram._linea_envio(env)


def test_un_aviso_encolado_se_deshace_con_su_transaccion(conn: sqlite3.Connection, settings: Settings) -> None:
    """ARCHITECTURE: el aviso va en la transacción del cambio; si esta se deshace, no sale ningún aviso."""
    from deca.db import transaccion

    activo = settings.model_copy(update={"telegram_bot_token": "1:t", "telegram_webhook_secret": "s" * 32})
    with pytest.raises(RuntimeError), transaccion(conn):
        notificaciones.encolar(conn, activo, "generado", [(None, "100")])
        raise RuntimeError("falla el cambio después de encolar")
    assert conn.execute("SELECT COUNT(*) FROM notificaciones").fetchone()[0] == 0
    with transaccion(conn):
        notificaciones.encolar(conn, activo, "generado", [(None, "100")])
    assert conn.execute("SELECT COUNT(*) FROM notificaciones").fetchone()[0] == 1


def test_hoy_del_bot_y_pantalla_del_conductor_ensenan_los_mismos_decas(
    client: TestClient, conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    hacer_form: Callable[..., DecaForm], oficina: Usuario, lucia: Usuario,
) -> None:
    """Antes el bot no enseñaba un DeCA generado hoy para mañana ni uno de ayer sin marcar en ruta; la web sí."""
    hoy = hoy_madrid(settings)

    def emitir(dias: int) -> Deca:
        form = hacer_form(fecha_transporte=hoy + timedelta(days=dias), conductor_id=lucia.id)
        return decas.generar(conn, settings, decas.crear_borrador(conn, form, oficina, settings).id, oficina)

    de_hoy, manana, ayer = emitir(0), emitir(1), emitir(-1)
    en_ruta = emitir(-2)
    decas.marcar_en_ruta(conn, en_ruta.id, oficina)
    entregado = emitir(-3)
    conn.execute("UPDATE decas SET estado = 'entregado' WHERE id = ?", (entregado.id,))
    esperados = [en_ruta.id, ayer.id, de_hoy.id, manana.id]  # cronológico
    assert [d.id for d in telegram.decas_de_hoy(conn, settings, lucia)] == esperados
    assert [d.id for d in decas.del_conductor(conn, lucia.id, hoy)] == esperados
    r = client.post("/login", data={"usuario": lucia.usuario, "pin": "5678"})
    assert r.status_code == 303
    pagina = client.get("/conductor").text
    assert all(d.numero in pagina for d in (de_hoy, manana, ayer, en_ruta)) and entregado.numero not in pagina


def test_la_version_sustituida_no_sale_en_hoy(
    conn: sqlite3.Connection, settings: Settings,
    hacer_form: Callable[..., DecaForm], oficina: Usuario, lucia: Usuario,
) -> None:
    """Tras modificar un DeCA, /hoy (bot y oficina) y la pantalla del conductor enseñan solo la versión vigente."""
    hoy = hoy_madrid(settings)
    form = hacer_form(fecha_transporte=hoy, conductor_id=lucia.id)
    viejo = decas.generar(conn, settings, decas.crear_borrador(conn, form, oficina, settings).id, oficina)
    nuevo = decas.modificar(conn, settings, viejo.id, form, "corrige el peso", oficina)
    assert [d.id for d in decas.emitidos_del_dia(conn, hoy)] == [nuevo.id]
    assert [d.id for d in telegram.decas_de_hoy(conn, settings, oficina)] == [nuevo.id]
    assert [d.id for d in decas.del_conductor(conn, lucia.id, hoy)] == [nuevo.id]

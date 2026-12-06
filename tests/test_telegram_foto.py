"""Foto del albarán enviada al bot: borrador desde foto o documento, chat no vinculado,
álbumes (``media_group_id``), fallo de OpenRouter o de descarga, migración v3 → v4 y filtro del access
log de uvicorn. Toda la red (Bot API, descarga de archivos y OpenRouter) la intercepta respx."""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from conftest_web import client  # noqa: F401  (fixture)
from fastapi.testclient import TestClient
from PIL import Image

from deca.config import Settings
from deca.db import SCHEMA_PATH, VERSION_ESQUEMA, connect, migrate
from deca.models import Cargador, DecaForm, EnvioForm, Usuario
from deca.services import decas, fichas, telegram
from deca.services.captura import AVISO_RESPALDO
from deca.web.app import FiltroRutasSecretas, create_app

TOKEN = "123456:TOKEN-de-pruebas"
SECRETO = "secreto-del-webhook-de-pruebas-0123456789"
API = f"https://api.telegram.org/bot{TOKEN}"
FICHEROS = f"https://api.telegram.org/file/bot{TOKEN}"
URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"
CHAT_LUCIA = "2001"
CHAT_OFICINA = "1001"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={
        "telegram_bot_token": TOKEN, "telegram_webhook_secret": SECRETO,
        "openrouter_api_key": "sk-or-prueba", "openrouter_base_url": "https://openrouter.test/api/v1",
    })


@pytest.fixture
def lucia(conn: sqlite3.Connection) -> Usuario:
    u = fichas.crear_usuario(conn, nombre="Lucía R.", usuario="lucia", pin="5678", rol="conductor")
    return fichas.vincular_telegram(conn, u.id, CHAT_LUCIA)


@pytest.fixture
def oficina(conn: sqlite3.Connection) -> Usuario:
    u = fichas.crear_usuario(conn, nombre="Oficina Ejemplo", usuario="oficina", pin="1234", rol="oficina")
    return fichas.vincular_telegram(conn, u.id, CHAT_OFICINA)


def _jpeg(color: tuple[int, int, int] = (230, 230, 230)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(buf, format="JPEG")
    return buf.getvalue()


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (600, 400), (200, 200, 200, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _modelo(**cambios: Any) -> httpx.Response:
    campos: dict[str, Any] = {
        "origen": {"valor": "Puerto de Vigo, terminal de Guixar", "confianza": "alta"},
        "destino": {"valor": "Polígono A Granxa, O Porriño", "confianza": "media"},
        "naturaleza": {"valor": "Bobinas de acero", "confianza": "alta"},
        "peso_kg": {"valor": "24500", "confianza": "baja"},
        "cargador_texto": {"valor": "CONSERVAS DEL ATLANTICO, SA", "confianza": "media"},
        "fecha": {"valor": "2026-10-05", "confianza": "alta"},
        "notas": None,
    }
    campos.update(cambios)
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(campos)}}]})


class Red:
    """Bot API, descarga de archivos y OpenRouter simulados; cada ``file_id`` sirve su imagen."""

    def __init__(self, mock: respx.MockRouter) -> None:
        self.mock = mock
        self.archivos: dict[str, bytes] = {}
        self.send = mock.post(f"{API}/sendMessage").respond(json={"ok": True, "result": {}})
        self.get_file = mock.post(f"{API}/getFile").mock(side_effect=self._get_file)
        self.descarga = mock.get(url__startswith=f"{FICHEROS}/").mock(side_effect=self._descargar)
        self.openrouter = mock.post(URL_OPENROUTER)
        self.openrouter.return_value = _modelo()

    def _get_file(self, request: httpx.Request) -> httpx.Response:
        file_id = parse_qs(request.content.decode())["file_id"][0]
        return httpx.Response(200, json={"ok": True, "result": {
            "file_id": file_id, "file_size": len(self.archivos[file_id]), "file_path": f"photos/{file_id}.jpg"}})

    def _descargar(self, request: httpx.Request) -> httpx.Response:
        file_id = request.url.path.rsplit("/", 1)[-1].removesuffix(".jpg")
        return httpx.Response(200, content=self.archivos[file_id])

    def textos(self) -> list[str]:
        return [parse_qs(c.request.content.decode())["text"][0] for c in self.send.calls]


@pytest.fixture
def red() -> Iterator[Red]:
    with respx.mock(assert_all_called=False) as mock:
        yield Red(mock)


def _webhook(c: TestClient, mensaje: dict[str, Any], chat_id: str) -> None:
    update = {"update_id": 1, "message": {"message_id": 7, "chat": {"id": int(chat_id), "type": "private"},
                                          **mensaje}}
    r = c.post(f"/telegram/webhook/{SECRETO}", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": SECRETO})
    assert r.status_code == 200


def _foto(red: Red, file_id: str, datos: bytes, **extra: Any) -> dict[str, Any]:
    red.archivos[file_id] = datos
    # Telegram manda varios tamaños, de menor a mayor: solo se descarga el último
    return {"photo": [{"file_id": f"{file_id}-mini", "file_size": 900, "width": 90, "height": 67},
                      {"file_id": file_id, "file_size": len(datos), "width": 800, "height": 600}], **extra}


def _fotos(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM fotos ORDER BY id").fetchall()


# ---------------------------------------------------------------- una foto


def test_foto_de_conductor_crea_borrador_y_responde(
    client: TestClient, red: Red, conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    cargador: Cargador, lucia: Usuario, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _webhook(client, _foto(red, "grande", _jpeg()), CHAT_LUCIA)

    assert red.get_file.call_count == 1 and red.openrouter.call_count == 1
    assert parse_qs(red.get_file.calls.last.request.content.decode())["file_id"] == ["grande"]
    fotos = _fotos(conn)
    assert len(fotos) == 1 and fotos[0]["deca_id"] is not None and fotos[0]["telegram_media_group"] is None
    assert re.fullmatch(r"fotos/\d{4}/\d{2}/[0-9a-f]{64}\.jpg", fotos[0]["ruta"])
    assert (settings.data_dir / fotos[0]["ruta"]).is_file()
    deca, envios, _ = decas.obtener(conn, fotos[0]["deca_id"])
    assert deca.estado == "borrador" and deca.conductor_id == lucia.id and deca.cargador_id == cargador.id
    assert envios[0].origen == "Puerto de Vigo, terminal de Guixar" and envios[0].foto_id == fotos[0]["id"]
    assert deca.fecha_transporte.isoformat() == "2026-10-05"

    [texto] = red.textos()
    assert texto.startswith("<b>Borrador creado</b>")
    assert "Origen: Puerto de Vigo, terminal de Guixar (alta)" in texto
    assert "Destino: Polígono A Granxa, O Porriño (media)" in texto
    assert "Naturaleza: Bobinas de acero (alta)" in texto
    assert "Peso: 24.500 kg (baja)" in texto and "Fecha: 05/10/2026 (alta)" in texto
    assert "Cargador sugerido: Conservas del Atlántico S.A. (media)" in texto
    assert f'<a href="https://deca.test/decas/{deca.id}/editar">Revisa y genera el DeCA en la app</a>' in texto
    assert "Aviso" not in texto
    assert TOKEN not in caplog.text


def test_documento_png_de_oficina_con_regla_del_vehiculo(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador,  # noqa: F811
    oficina: Usuario,
) -> None:
    otro = fichas.crear_cargador(conn, razon_social="Piensos del Norte S.A.", nif="A36000001", domicilio="Fontelo")
    veh = fichas.crear_vehiculo(conn, matricula="2222BBB", tipo="tractora", cargador_defecto_id=otro.id,
                                destino_defecto="PIENOR, Fontelo")
    fichas.actualizar_usuario(conn, oficina.id, vehiculo_habitual_id=veh.id)
    red.openrouter.return_value = _modelo(destino={"valor": None, "confianza": "baja"})  # la regla rellena
    red.archivos["doc"] = _png()
    _webhook(client, {"document": {"file_id": "doc", "mime_type": "image/png", "file_name": "albaran.png",
                                   "file_size": len(red.archivos["doc"])}}, CHAT_OFICINA)

    [foto] = _fotos(conn)
    deca, envios, _ = decas.obtener(conn, foto["deca_id"])
    assert deca.conductor_id is None and deca.cargador_id == otro.id and envios[0].destino == "PIENOR, Fontelo"
    [texto] = red.textos()
    assert "Borrador creado" in texto and f"/decas/{deca.id}/editar" in texto
    assert "Destino: PIENOR, Fontelo (regla del vehículo)" in texto
    assert "Cargador: Piensos del Norte S.A. (regla del vehículo)" in texto


def test_chat_no_vinculado_recibe_instrucciones_sin_descarga(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    _webhook(client, _foto(red, "ajena", _jpeg()), "777")
    assert red.get_file.call_count == 0 and red.descarga.call_count == 0 and red.openrouter.call_count == 0
    assert _fotos(conn) == [] and decas.buscar(conn) == []
    [texto] = red.textos()
    assert "primero vincula este chat" in texto and "/start CODIGO" in texto


def test_documento_que_no_es_imagen(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    # (un PDF ya no es «otra cosa»: es un DeCA de tercero, ver tests/test_terceros.py)
    _webhook(client, {"document": {"file_id": "zip", "mime_type": "application/zip"}}, CHAT_LUCIA)
    assert red.get_file.call_count == 0 and _fotos(conn) == []
    assert "JPEG o PNG" in red.textos()[0]


def test_error_500_de_openrouter_crea_borrador_con_aviso(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    red.openrouter.return_value = httpx.Response(500, json={"error": "boom"})
    _webhook(client, _foto(red, "f1", _jpeg()), CHAT_LUCIA)
    [foto] = _fotos(conn)
    deca, envios, _ = decas.obtener(conn, foto["deca_id"])
    assert deca.estado == "borrador" and envios[0].origen == ""
    [texto] = red.textos()
    assert "Borrador creado" in texto
    assert "Aviso: No se pudo leer la foto: El servicio de lectura respondió HTTP 500" in texto
    assert "Cargador: sin identificar, elígelo en la app" in texto
    assert f"/decas/{deca.id}/editar" in texto


def test_fallo_de_descarga_avisa_sin_borrador(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    red.descarga.side_effect = None
    red.descarga.return_value = httpx.Response(500)
    _webhook(client, _foto(red, "f1", _jpeg()), CHAT_LUCIA)
    assert _fotos(conn) == [] and red.openrouter.call_count == 0
    assert red.textos() == [telegram.FOTO_SIN_DESCARGA]
    assert "Descarga de archivo de Telegram falló" in caplog.text and TOKEN not in caplog.text


# ---------------------------------------------------------------- álbum


def test_album_de_dos_fotos_un_borrador_con_un_movimiento_por_albaran(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    # Carga fraccionada: dos albaranes del mismo viaje. La primera foto no deja leer el cargador; la
    # segunda sí. Cada albarán es su propia línea, con sus datos y su nº de albarán.
    red.openrouter.side_effect = [
        _modelo(cargador_texto={"valor": None, "confianza": "baja"},
                numero_albaran={"valor": "ABC-00012345", "confianza": "alta"}),
        _modelo(origen={"valor": "Punta Ejemplo, Costanova", "confianza": "alta"},
                naturaleza={"valor": "Centeno", "confianza": "media"},
                peso_kg={"valor": "30.020", "confianza": "alta"},
                numero_albaran={"valor": "ALB-100200", "confianza": "media"}),
    ]
    _webhook(client, _foto(red, "a1", _jpeg((10, 10, 10)), media_group_id="G1"), CHAT_LUCIA)
    _webhook(client, _foto(red, "a2", _jpeg((250, 250, 250)), media_group_id="G1"), CHAT_LUCIA)

    fotos = _fotos(conn)
    assert len(fotos) == 2 and fotos[0]["deca_id"] == fotos[1]["deca_id"]
    assert [f["telegram_media_group"] for f in fotos] == ["G1", "G1"]
    assert len(decas.buscar(conn)) == 1
    deca, envios, _ = decas.obtener(conn, fotos[0]["deca_id"])
    assert [(e.origen, e.naturaleza, e.peso_kg, e.numero_albaran, e.foto_id) for e in envios] == [
        ("Puerto de Vigo, terminal de Guixar", "Bobinas de acero", 24500, "ABC-00012345", fotos[0]["id"]),
        ("Punta Ejemplo, Costanova", "Centeno", 30020, "ALB-100200", fotos[1]["id"]),
    ]
    assert deca.cargador_id == cargador.id  # el cargador del DeCA sale de la foto que lo deja leer
    acciones = [a["accion"] for a in conn.execute("SELECT accion FROM auditoria WHERE deca_id = ?", (deca.id,))]
    assert acciones == ["crear_borrador", "adjuntar_foto"]  # no cuenta como edición humana

    primero, segundo = red.textos()
    assert primero.startswith("<b>Borrador creado</b>") and "Nº de albarán: ABC-00012345 (alta)" in primero
    assert segundo.startswith("<b>Albarán 2 añadido al borrador</b>")
    # Resumen del DeCA con todos sus movimientos solo cuando ya hay más de uno
    assert "Resumen del DeCA" not in primero
    assert "<b>Resumen del DeCA: 2 movimientos</b>" in segundo
    assert ("1. Puerto de Vigo, terminal de Guixar → Polígono A Granxa, O Porriño · Bobinas de acero · "
            "24.500 kg · albarán ABC-00012345") in segundo
    assert ("2. Punta Ejemplo, Costanova → Polígono A Granxa, O Porriño · Centeno · 30.020 kg · "
            "albarán ALB-100200") in segundo
    assert "Origen: Punta Ejemplo, Costanova (alta)" in segundo and "Peso: 30.020 kg (alta)" in segundo
    assert f"/decas/{deca.id}/editar" in primero and f"/decas/{deca.id}/editar" in segundo


def test_album_no_pisa_lo_editado_por_una_persona(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    otro = fichas.crear_cargador(conn, razon_social="Transportes Bouzas S.L.", nif="B36999999",
                                 domicilio="Vigo")
    red.openrouter.side_effect = [
        _modelo(naturaleza={"valor": None, "confianza": "baja"}),
        _modelo(origen={"valor": "Muelle de Bouzas", "confianza": "alta"},
                cargador_texto={"valor": "TRANSPORTES BOUZAS SL", "confianza": "alta"},
                fecha={"valor": "2026-10-09", "confianza": "alta"}),
    ]
    _webhook(client, _foto(red, "b1", _jpeg((10, 10, 10)), media_group_id="G2"), CHAT_LUCIA)
    [foto] = _fotos(conn)
    deca, envios, _ = decas.obtener(conn, foto["deca_id"])
    # Una persona corrige el origen en la app antes de que llegue la segunda foto
    decas.actualizar_borrador(conn, deca.id, DecaForm(
        cargador_id=cargador.id, fecha_transporte=deca.fecha_transporte, matricula_tractora="",
        conductor_id=lucia.id, envios=[EnvioForm(origen="Terminal de Guixar (corregido)", destino=envios[0].destino,
                                               naturaleza="", peso_kg=envios[0].peso_kg, foto_id=foto["id"])],
    ), lucia)
    _webhook(client, _foto(red, "b2", _jpeg((250, 250, 250)), media_group_id="G2"), CHAT_LUCIA)

    despues, envios, _ = decas.obtener(conn, deca.id)
    assert envios[0].origen == "Terminal de Guixar (corregido)" and envios[0].naturaleza == ""  # intacta
    assert envios[1].origen == "Muelle de Bouzas"  # el albarán nuevo es una línea nueva
    # Hubo edición humana: ni el cargador ni la fecha del DeCA cambian por la foto nueva
    assert despues.cargador_id == cargador.id != otro.id
    assert despues.fecha_transporte == deca.fecha_transporte
    assert "Albarán 2 añadido al borrador" in red.textos()[-1]
    # El bot anuncia el cargador que eligió la persona, no el que sugiere la foto nueva
    assert "Cargador: Conservas del Atlántico S.A. (elegido en la app)" in red.textos()[-1]
    assert "Bouzas S.L." not in red.textos()[-1]


def test_album_la_confianza_del_cargador_es_la_de_la_fusion(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    red.openrouter.side_effect = [
        _modelo(cargador_texto={"valor": "CONSERVAS DEL ATLANTICO, SA", "confianza": "alta"}),
        _modelo(cargador_texto={"valor": None, "confianza": "baja"}),
    ]
    _webhook(client, _foto(red, "f1", _jpeg((10, 10, 10)), media_group_id="G7"), CHAT_LUCIA)
    _webhook(client, _foto(red, "f2", _jpeg((250, 250, 250)), media_group_id="G7"), CHAT_LUCIA)
    assert "Cargador sugerido: Conservas del Atlántico S.A. (alta)" in red.textos()[-1]


def test_foto_repetida_del_album_no_duplica_el_movimiento(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    _webhook(client, _foto(red, "r1", _jpeg((10, 10, 10)), media_group_id="G8"), CHAT_LUCIA)
    _webhook(client, _foto(red, "r2", _jpeg((10, 10, 10)), media_group_id="G8"), CHAT_LUCIA)
    [foto] = _fotos(conn)
    assert len(decas.obtener(conn, foto["deca_id"])[1]) == 1 and red.openrouter.call_count == 1
    assert red.textos()[-1] == "Esta foto ya está en el borrador: no la añado otra vez."


def test_album_de_seis_fotos_se_queda_en_cinco_albaranes(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    for i in range(6):
        _webhook(client, _foto(red, f"m{i}", _jpeg((i * 40, 10, 10)), media_group_id="G6"), CHAT_LUCIA)
    [deca] = decas.buscar(conn)
    _, envios, _ = decas.obtener(conn, deca.id)
    assert len(envios) == 5 and len(_fotos(conn)) == 5
    assert red.openrouter.call_count == 5  # la sexta no se lee
    assert red.textos()[-1] == telegram.FOTO_MAXIMO


def test_album_de_otro_usuario_o_caducado_crea_borrador_nuevo(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador,  # noqa: F811
    lucia: Usuario, oficina: Usuario,
) -> None:
    _webhook(client, _foto(red, "c1", _jpeg((10, 10, 10)), media_group_id="G3"), CHAT_LUCIA)
    _webhook(client, _foto(red, "c2", _jpeg((250, 250, 250)), media_group_id="G3"), CHAT_OFICINA)
    assert len(decas.buscar(conn)) == 2
    conn.execute("UPDATE decas SET creado_en = '2020-01-01T00:00:00Z'")
    _webhook(client, _foto(red, "c3", _jpeg((120, 120, 120)), media_group_id="G3"), CHAT_LUCIA)
    assert len(decas.buscar(conn)) == 3
    assert all(t.startswith("<b>Borrador creado</b>") for t in red.textos())


# ---------------------------------------------------------------- migración v3 → v4


def test_migracion_v3_a_v4(tmp_path: Path) -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    sql_v3 = re.sub(r",\n\s*-- v4:[^\n]*\n\s*telegram_media_group TEXT\);", ");", sql)
    assert "telegram_media_group" not in sql_v3 and "telegram_chat_id" in sql_v3
    s = Settings(_env_file=None, data_dir=tmp_path / "v3", secret_key="clave-de-pruebas-suficientemente-larga")
    conn = connect(s)
    conn.executescript(f"BEGIN;\n{sql_v3}\nPRAGMA user_version = 3;\nCOMMIT;")
    conn.execute("INSERT INTO usuarios (nombre, usuario, pin_hash, rol, creado_en)"
                 " VALUES ('Oficina', 'oficina', 'x', 'oficina', '2026-09-30T00:00:00Z')")
    conn.execute("INSERT INTO fotos (ruta, sha256, subido_por, subido_en) VALUES ('fotos/a.jpg', 'x', 1, 'z')")

    migrate(conn)
    assert VERSION_ESQUEMA >= 4
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    fila = conn.execute("SELECT ruta, telegram_media_group FROM fotos").fetchone()
    assert fila["ruta"] == "fotos/a.jpg" and fila["telegram_media_group"] is None
    migrate(conn)  # idempotente
    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    conn.close()


# ---------------------------------------------------------------- access log de uvicorn


def test_filtro_access_log_tapa_el_secreto(caplog: pytest.LogCaptureFixture) -> None:
    filtro = FiltroRutasSecretas()
    registro = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", f"/telegram/webhook/{SECRETO}?x=1", "1.1", 200), None,
    )
    assert filtro.filter(registro) is True
    assert registro.getMessage() == '127.0.0.1:5000 - "POST /telegram/webhook/***?x=1 HTTP/1.1" 200'
    otro = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                             f"GET /telegram/webhook/{SECRETO} y /decas/1", None, None)
    filtro.filter(otro)
    assert otro.getMessage() == "GET /telegram/webhook/*** y /decas/1"

    # Instalado por create_app sobre el logger real (una sola vez aunque se cree la app varias veces)
    acceso = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, FiltroRutasSecretas) for f in acceso.filters) <= 1


def test_create_app_instala_el_filtro(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    acceso = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, FiltroRutasSecretas) for f in acceso.filters) == 1
    caplog.set_level(logging.INFO, logger="uvicorn.access")
    acceso.info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:1", "POST", f"/telegram/webhook/{SECRETO}", "1.1", 200)
    assert SECRETO not in caplog.text and "/telegram/webhook/***" in caplog.text


def test_foto_de_album_tras_generar_abre_otro_borrador(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    """Oficina genera el borrador mientras llega la 2.ª foto del álbum: no se cuelga del DeCA generado."""
    _webhook(client, _foto(red, "a1", _jpeg((10, 10, 10)), media_group_id="G1"), CHAT_LUCIA)
    [primera] = _fotos(conn)
    generado = primera["deca_id"]
    conn.execute("UPDATE decas SET estado = 'generado' WHERE id = ?", (generado,))  # lo generó oficina
    # Carrera: el álbum aún lo ve como borrador cuando llega la foto
    from deca.services import captura

    with pytest.raises(decas.TransicionInvalida):
        captura.adjuntar_foto_a_borrador(conn, client.app.state.settings, lucia, generado,
                                         _jpeg((250, 250, 250)), "G1")
    assert [f["deca_id"] for f in _fotos(conn)] == [generado]  # nada ligado al generado
    _webhook(client, _foto(red, "a2", _jpeg((250, 250, 250)), media_group_id="G1"), CHAT_LUCIA)
    fotos = _fotos(conn)
    assert len(fotos) == 2 and fotos[1]["deca_id"] not in (None, generado)
    assert red.textos()[-1].startswith("<b>Borrador creado</b>")


# ---------------------------------------------------------------- lectura con el modelo de respaldo


@pytest.fixture
def con_respaldo(settings: Settings) -> Settings:
    return settings.model_copy(update={"openrouter_model_respaldo": "openai/gpt-6-luna"})


def test_lectura_del_respaldo_avisa_en_el_bot_y_en_el_formulario(
    con_respaldo: Settings, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,
) -> None:

    # El principal da 429 y lee el respaldo, que dice «alta»: todo debe quedar en «baja»
    red.openrouter.side_effect = [httpx.Response(429), _modelo(
        numero_albaran={"valor": "ALB-84992", "confianza": "alta"})]
    with TestClient(create_app(con_respaldo), base_url="https://testserver", follow_redirects=False) as c:
        _webhook(c, _foto(red, "f1", _jpeg()), CHAT_LUCIA)
        [foto] = _fotos(conn)
        guardado = json.loads(foto["extraccion_json"])
        assert guardado["respaldo"] is True and guardado["modelo"] == "openai/gpt-6-luna"
        assert foto["modelo"] == "openai/gpt-6-luna"

        [texto] = red.textos()
        assert AVISO_RESPALDO in texto
        assert "Origen: Puerto de Vigo, terminal de Guixar (baja)" in texto
        assert "Nº de albarán: ALB-84992 (baja)" in texto and "(alta)" not in texto

        fichas.crear_usuario(conn, nombre="Ana", usuario="ana", pin="1234", rol="oficina")
        assert c.post("/login", data={"usuario": "ana", "pin": "1234"}).status_code == 303
        html = c.get(f"/decas/{foto['deca_id']}/editar").text
    assert html.count(AVISO_RESPALDO) == 1
    assert re.search(r'name="envio_numero_albaran" value="ALB-84992"[^>]*data-confianza="baja"', html)
    assert 'data-confianza="alta"' not in html


def test_lectura_del_principal_no_avisa_del_respaldo(
    client: TestClient, red: Red, conn: sqlite3.Connection, cargador: Cargador, lucia: Usuario,  # noqa: F811
) -> None:
    _webhook(client, _foto(red, "f1", _jpeg()), CHAT_LUCIA)
    [texto] = red.textos()
    assert AVISO_RESPALDO not in texto
    assert json.loads(_fotos(conn)[0]["extraccion_json"])["respaldo"] is False

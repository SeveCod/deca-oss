"""Vigilancia de la lectura: avisa a oficina cuando falla en bloque o una persona repite fotos."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest
import respx

from deca.config import Settings
from deca.models import Cargador, DecaForm, EnvioForm, Usuario
from deca.services import decas, fichas, vigilancia
from deca.tiempo import ahora_utc, iso_utc

TOKEN = "123:ABC"
API = f"https://api.telegram.org/bot{TOKEN}"
AHORA = ahora_utc()  # la auditoría sella con el reloj real: los tests no pueden simular otra hora
ERROR = json.dumps({"error": "El servicio de lectura respondió HTTP 404"})
LEIDA = json.dumps({"error": None, "origen": {"valor": "Fontelo"}})


@pytest.fixture(autouse=True)
def _ahora_al_empezar_el_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """``AHORA`` del import se queda atrás si la suite tarda: las alertas que sella la auditoría con el reloj
    real parecerían posteriores a ``AHORA`` y la espera entre avisos no cuadraría. Cada test parte de la hora real."""
    monkeypatch.setitem(globals(), "AHORA", ahora_utc())


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"telegram_bot_token": TOKEN, "telegram_webhook_secret": "s",
                                       "telegram_oficina_chat_id": "1001"})


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.post("/sendMessage", name="sendMessage").respond(json={"ok": True, "result": {}})
        yield mock


@pytest.fixture
def celia(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Celia Ejemplo", usuario="celia", pin="5678", rol="conductor")


def _borrador(conn: sqlite3.Connection, settings: Settings, celia: Usuario, cargador_id: int) -> int:
    form = DecaForm(cargador_id=cargador_id, fecha_transporte=AHORA.date(), envios=[EnvioForm()])
    return decas.crear_borrador(conn, form, celia, settings).id


def _foto(conn: sqlite3.Connection, deca_id: int, usuario: Usuario, hace_min: int, extraccion: str | None) -> None:
    conn.execute(
        "INSERT INTO fotos (deca_id, ruta, sha256, subido_por, subido_en, extraccion_json) VALUES (?,?,?,?,?,?)",
        (deca_id, "fotos/x.jpg", f"{deca_id}-{hace_min}", usuario.id, iso_utc(AHORA - timedelta(minutes=hace_min)),
         extraccion))


def _fotos(conn: sqlite3.Connection, settings: Settings, celia: Usuario, cargador: Cargador,
           hace_min: list[int], extraccion: str | None) -> None:
    """Un borrador con su foto por cada ``hace_min`` (minutos antes de ``AHORA``)."""
    for m in hace_min:
        _foto(conn, _borrador(conn, settings, celia, cargador.id), celia, m, extraccion)


def test_tres_fotos_sin_lectura_avisan_a_oficina(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    _fotos(conn, settings, celia, cargador, [20, 19, 18], ERROR)
    enviados = vigilancia.vigilar(conn, settings, AHORA)
    assert any("falla" in m and "HTTP 404" in m for m in enviados)
    assert api["sendMessage"].call_count >= 1


def test_con_una_lectura_buena_en_medio_no_hay_aviso(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    for i, ext in enumerate((ERROR, LEIDA, ERROR)):
        _foto(conn, _borrador(conn, settings, celia, cargador.id), celia, 20 - i, ext)
    assert vigilancia.vigilar(conn, settings, AHORA) == []
    assert api["sendMessage"].call_count == 0


def test_fotos_viejas_no_cuentan(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    _fotos(conn, settings, celia, cargador, [120, 121, 122], ERROR)
    assert vigilancia.vigilar(conn, settings, AHORA) == []


def test_foto_sin_lectura_guardada_cuenta_como_fallo(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    _fotos(conn, settings, celia, cargador, [20, 19, 18], None)
    assert vigilancia.vigilar(conn, settings, AHORA)


def test_no_repite_el_aviso_hasta_pasada_la_espera(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    _fotos(conn, settings, celia, cargador, [20, 19, 18], ERROR)
    primera = vigilancia.vigilar(conn, settings, AHORA)
    assert primera and not vigilancia.vigilar(conn, settings, AHORA + timedelta(minutes=5))
    # nivel, no flanco: sigue roto → vuelve a avisar pasada la espera
    assert vigilancia.vigilar(conn, settings, AHORA + timedelta(minutes=vigilancia.ESPERA_MIN + 1))


def test_reintentos_de_una_persona_avisan_aunque_la_lectura_funcione(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    _fotos(conn, settings, celia, cargador, [5, 4, 3], LEIDA)
    enviados = vigilancia.vigilar(conn, settings, AHORA)
    assert len(enviados) == 1 and "Celia Ejemplo" in enviados[0]


def test_un_album_en_un_solo_borrador_no_es_reintento(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    borrador = _borrador(conn, settings, celia, cargador.id)
    for i in range(5):
        _foto(conn, borrador, celia, 5 - i, LEIDA)
    assert vigilancia.vigilar(conn, settings, AHORA) == []


def test_sin_telegram_no_envia_ni_anota(
    conn: sqlite3.Connection, settings: Settings, celia: Usuario, cargador: Cargador,
) -> None:
    sin = settings.model_copy(update={"telegram_bot_token": ""})
    _fotos(conn, sin, celia, cargador, [20, 19, 18], ERROR)
    assert vigilancia.vigilar(conn, sin, AHORA) == []
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = ?", (vigilancia.ACCION,)).fetchone()[0] == 0


def test_avisa_a_todos_los_chats_de_oficina(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    """``sum`` y no ``any``: con ``any`` el primer envío bueno dejaría sin aviso al resto."""
    ana = fichas.crear_usuario(conn, nombre="Ana Oficina", usuario="ana", pin="1234", rol="oficina")
    conn.execute("UPDATE usuarios SET telegram_chat_id = '2002' WHERE id = ?", (ana.id,))
    _fotos(conn, settings, celia, cargador, [20, 19, 18], ERROR)
    assert vigilancia.vigilar(conn, settings, AHORA)
    assert api["sendMessage"].call_count == 2  # grupo de oficina + Ana, una regla


def test_sin_destinatarios_no_anota_y_reintenta(
    conn: sqlite3.Connection, settings: Settings, api: respx.MockRouter, celia: Usuario, cargador: Cargador,
) -> None:
    sin_chat = settings.model_copy(update={"telegram_oficina_chat_id": ""})
    _fotos(conn, sin_chat, celia, cargador, [20, 19, 18], ERROR)
    assert vigilancia.vigilar(conn, sin_chat, AHORA) == []
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = ?", (vigilancia.ACCION,)).fetchone()[0] == 0
    assert vigilancia.vigilar(conn, settings, AHORA)  # al volver a haber chat, avisa


# ---------------------------------------------------------------- latido de la tarea diaria y de la copia

def _ejecutada(conn: sqlite3.Connection, accion: str) -> None:
    from deca.services import auditoria

    auditoria.registrar(conn, deca_id=None, accion=accion, usuario=None, antes=None, despues={})


def test_sin_tarea_diaria_ni_copia_en_26_horas_avisa(conn: sqlite3.Connection, settings: Settings, celia: Usuario,
                                                       api: respx.MockRouter) -> None:
    """Nivel, no flanco: si la tarea diaria o la copia no corren, las URL no se retiran, no se purga y no hay copia."""
    mensajes = vigilancia.vigilar(conn, settings, AHORA + timedelta(hours=vigilancia.HORAS_SIN_TAREA + 1))
    assert any("tarea diaria" in m for m in mensajes) and any("copia" in m for m in mensajes)


def test_con_tarea_y_copia_recientes_no_avisa(conn: sqlite3.Connection, settings: Settings, celia: Usuario,
                                               api: respx.MockRouter) -> None:
    _ejecutada(conn, vigilancia.ACCION_TAREA_DIARIA)
    _ejecutada(conn, vigilancia.ACCION_COPIA)
    assert vigilancia.vigilar(conn, settings, AHORA + timedelta(hours=vigilancia.HORAS_SIN_TAREA - 1)) == []


def test_instalacion_recien_hecha_no_avisa(conn: sqlite3.Connection, settings: Settings, celia: Usuario,
                                           api: respx.MockRouter) -> None:
    """Cuenta desde el primer usuario: una instalación nueva tiene un día para su primera tarea."""
    assert vigilancia.vigilar(conn, settings, AHORA + timedelta(hours=1)) == []


def test_la_tarea_diaria_y_la_copia_dejan_latido(conn: sqlite3.Connection, settings: Settings, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from deca.services import tareas

    tareas.tarea_diaria(conn, settings)
    n = conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = ?", (vigilancia.ACCION_TAREA_DIARIA,))
    assert n.fetchone()[0] == 1
    assert vigilancia.ultima_ejecucion(conn, vigilancia.ACCION_COPIA) is None
    tareas.registrar_copia(conn, tmp_path / "deca-x.sqlite")
    assert vigilancia.ultima_ejecucion(conn, vigilancia.ACCION_COPIA) is not None


def test_el_recordatorio_de_tarea_parada_espera_6_horas(conn: sqlite3.Connection, settings: Settings, celia: Usuario,
                                                       api: respx.MockRouter) -> None:
    t = AHORA + timedelta(hours=vigilancia.HORAS_SIN_TAREA + 1)
    for clave in ("tarea_diaria", "copia"):  # avisos ya dados hace 1 h (la auditoría sella con el reloj real)
        conn.execute(
            "INSERT INTO auditoria (accion, usuario, fecha_hora, despues_json) VALUES (?, 'sistema', ?, ?)",
            (vigilancia.ACCION, iso_utc(t - timedelta(hours=1)), json.dumps({"clave": clave})))
    assert vigilancia.vigilar(conn, settings, t) == []  # con la espera general (30 min) ya habría repetido
    despues = t + timedelta(minutes=vigilancia.ESPERA_TAREAS_MIN)
    assert len(vigilancia.vigilar(conn, settings, despues)) == 2

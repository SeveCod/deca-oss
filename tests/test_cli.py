"""CLI ``python -m deca`` ejecutado in-process con ``main(argv)``; sin red."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx

from deca import __main__ as cli
from deca.auth import verify_pin
from deca.config import Settings
from deca.db import VERSION_ESQUEMA
from deca.models import Deca, Usuario
from deca.tiempo import a_madrid, ahora_utc, iso_utc


@pytest.fixture
def entorno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Aísla ``Settings()``: sin .env (cwd temporal) y con el data_dir en tmp_path."""
    monkeypatch.chdir(tmp_path)
    for var in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SECRET_KEY", "clave-de-pruebas-suficientemente-larga")
    return tmp_path / "data"


def _bd(data: Path) -> sqlite3.Connection:
    c = sqlite3.connect(data / "deca.sqlite")
    c.row_factory = sqlite3.Row
    return c


def test_migrate_crea_la_bd(entorno: Path) -> None:
    assert cli.main(["migrate"]) == 0
    c = _bd(entorno)
    assert c.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA
    assert c.execute("SELECT COUNT(*) FROM decas").fetchone()[0] == 0
    c.close()
    assert cli.main(["migrate"]) == 0  # idempotente


def test_crear_usuario(entorno: Path) -> None:
    assert cli.main(["crear-usuario", "--usuario", "Admin", "--rol", "oficina", "--pin", "1234"]) == 0
    c = _bd(entorno)
    fila = c.execute("SELECT usuario, nombre, rol, pin_hash FROM usuarios").fetchone()
    assert (fila["usuario"], fila["nombre"], fila["rol"]) == ("admin", "Admin", "oficina")
    assert verify_pin("1234", fila["pin_hash"])
    c.close()


def test_crear_usuario_duplicado_o_pin_malo_sale_con_1(entorno: Path) -> None:
    assert cli.main(["crear-usuario", "--usuario", "admin", "--rol", "oficina", "--pin", "1234"]) == 0
    assert cli.main(["crear-usuario", "--usuario", "admin", "--rol", "conductor", "--pin", "5678"]) == 1
    assert cli.main(["crear-usuario", "--usuario", "otro", "--rol", "conductor", "--pin", "12"]) == 1
    c = _bd(entorno)
    assert [r[0] for r in c.execute("SELECT usuario FROM usuarios")] == ["admin"]
    c.close()


def test_uso_incorrecto_sale_con_2(entorno: Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["crear-usuario", "--usuario", "x", "--rol", "jefe"])
    assert e.value.code == 2


def test_tarea_diaria_entrega_y_retira_url_vencida(
    entorno: Path, settings: Settings, conn: sqlite3.Connection, deca_generado: Callable[..., Deca],
) -> None:
    # La BD y los PDF de las fixtures viven en tmp_path/data, el mismo DATA_DIR del entorno del CLI
    assert settings.data_dir == entorno
    hoy = a_madrid(ahora_utc()).date()
    vencido = deca_generado(fecha_transporte=hoy - timedelta(days=settings.dias_entrega_automatica))
    # Mediodía de Madrid del día límite: «ahora − N días» en UTC cambia de día de Madrid de noche y con el
    # cambio de hora (falló el 26-10-2026 a las 23 h, al día siguiente del paso a horario de invierno)
    creado = datetime.combine(hoy - timedelta(days=settings.dias_entrega_automatica), time(12),
                              tzinfo=ZoneInfo(settings.zona_horaria))
    conn.execute("UPDATE decas SET creado_en = ? WHERE id = ?", (iso_utc(creado), vencido.id))
    vigente = deca_generado(fecha_transporte=hoy)
    assert (settings.data_dir / "public" / f"{vencido.uuid_url}.pdf").exists()

    assert cli.main(["tarea-diaria"]) == 0

    filas = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, url_activa, estado FROM decas")}
    assert filas[vencido.id] == (0, "entregado") and filas[vigente.id] == (1, "generado")
    assert not (settings.data_dir / "public" / f"{vencido.uuid_url}.pdf").exists()
    assert (settings.data_dir / "public" / f"{vigente.uuid_url}.pdf").exists()


def test_backup_crea_copia_legible(
    entorno: Path, tmp_path: Path, conn: sqlite3.Connection, usuario_oficina: Usuario
) -> None:
    destino = tmp_path / "copias"
    assert cli.main(["backup", "--destino", str(destino)]) == 0
    copias = list(destino.glob("deca-*.sqlite"))
    assert len(copias) == 1
    c = sqlite3.connect(copias[0])
    assert c.execute("SELECT usuario FROM usuarios").fetchall() == [("ana",)]
    c.close()
    # deja latido para `vigilar` (en la BD de la app, no en la copia)
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = 'copia_bd'").fetchone()[0] == 1


def test_backup_sin_bd_sale_con_1(entorno: Path, tmp_path: Path) -> None:
    destino = tmp_path / "copias"
    assert cli.main(["backup", "--destino", str(destino)]) == 1
    assert not destino.exists() or not list(destino.glob("*.sqlite"))


def test_telegram_cola_sin_token_no_hace_red_ni_toca_la_cola(
    entorno: Path, settings: Settings, conn: sqlite3.Connection, usuario_oficina: Usuario
) -> None:
    conn.execute(
        "INSERT INTO notificaciones (chat_id, usuario_id, tipo, estado, proximo_intento_en, creado_en)"
        " VALUES ('1', ?, 'generado', 'pendiente', '2000-01-01T00:00:00Z', '2000-01-01T00:00:00Z')",
        (usuario_oficina.id,),
    )
    with respx.mock(assert_all_called=False) as router:  # cualquier petición no mockeada lanzaría
        assert cli.main(["telegram-cola"]) == 0
        assert not router.calls
    fila = conn.execute("SELECT estado, intentos FROM notificaciones").fetchone()
    assert tuple(fila) == ("pendiente", 0)


@pytest.mark.parametrize("comando", [["telegram-webhook"], ["telegram-probar", "--usuario", "ana"]])
def test_telegram_sin_token_falla_sin_red(entorno: Path, comando: list[str]) -> None:
    with respx.mock(assert_all_called=False) as router:
        assert cli.main(comando) == 1
        assert not router.calls


def test_releer_tercero_solo_con_usuario_de_oficina(entorno: Path) -> None:
    assert cli.main(["migrate"]) == 0
    assert cli.main(["crear-usuario", "--usuario", "lucia", "--rol", "conductor", "--pin", "5678"]) == 0
    assert cli.main(["releer-tercero", "--id", "1", "--usuario", "lucia"]) == 1
    assert cli.main(["releer-tercero", "--id", "1", "--usuario", "nadie"]) == 1


def test_version_sin_configuracion_valida(entorno: Path, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    import deca

    monkeypatch.setenv("DECA_EXPORT_TOKEN", "corto")  # configuración inválida: --version no la lee
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and deca.__version__ in capsys.readouterr().out


def test_estado_informa_de_la_ultima_tarea_diaria_y_copia(
    entorno: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """INSTALL: ``estado`` dice cuándo corrieron por última vez la tarea diaria y la copia (o «nunca»)."""
    assert cli.main(["migrate"]) == 0
    capsys.readouterr()
    assert cli.main(["estado"]) == 0
    salida = capsys.readouterr().out
    assert "ultima_tarea_diaria: nunca" in salida and "ultima_copia: nunca" in salida
    assert cli.main(["tarea-diaria"]) == 0
    assert cli.main(["backup", "--destino", str(tmp_path / "copias")]) == 0
    capsys.readouterr()
    assert cli.main(["estado"]) == 0
    salida = capsys.readouterr().out
    assert re.search(r"^ultima_tarea_diaria: \d{4}-\d\d-\d\dT", salida, re.MULTILINE)
    assert re.search(r"^ultima_copia: \d{4}-\d\d-\d\dT", salida, re.MULTILINE)


def test_estado_informa_version_empresa_y_telegram(entorno: Path, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    import deca

    assert cli.main(["estado"]) == 0
    salida = capsys.readouterr().out
    assert f"version: {deca.__version__}" in salida
    assert "empresa_completa: no" in salida and "telegram: no" in salida and "lectura_fotos: no" in salida
    for k, v in {"EMPRESA_RAZON_SOCIAL": "T. Ejemplo", "EMPRESA_NIF": "B00000000", "EMPRESA_DOMICILIO": "Calle 1",
                 "TELEGRAM_BOT_TOKEN": "1:abc", "TELEGRAM_WEBHOOK_SECRET": "s" * 32}.items():
        monkeypatch.setenv(k, v)
    assert cli.main(["estado"]) == 0
    salida = capsys.readouterr().out
    assert "empresa_completa: sí" in salida and "telegram: sí" in salida
    assert "1:abc" not in salida and "s" * 32 not in salida


def test_lo_que_crea_la_cli_no_es_legible_para_otros(entorno: Path) -> None:
    """Con systemd, `sudo -u deca python -m deca …` hereda umask 022: la BD nacería 0644. La CLI fija 027."""
    import os

    anterior = os.umask(0o022)
    try:
        assert cli.main(["migrate"]) == 0
        nuevo = os.umask(0o022)
    finally:
        os.umask(anterior)
    bd = entorno / "deca.sqlite"
    assert bd.stat().st_mode & 0o007 == 0
    assert nuevo == 0o027


def _sin_traceback(caplog: pytest.LogCaptureFixture) -> list[str]:
    assert not [r for r in caplog.records if r.exc_info], "la CLI no debe volcar un traceback"
    return [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]


def test_data_dir_que_es_un_fichero_da_un_mensaje_sin_traceback(
    entorno: Path, caplog: pytest.LogCaptureFixture
) -> None:
    entorno.write_text("no soy una carpeta", encoding="utf-8")
    assert cli.main(["migrate"]) == 1
    assert any(str(entorno) in m for m in _sin_traceback(caplog))


def test_env_que_no_es_utf8_da_un_mensaje_sin_traceback(entorno: Path, caplog: pytest.LogCaptureFixture) -> None:
    (entorno.parent / ".env").write_bytes(b"EMPRESA_NIF=\xff\n")  # p. ej. guardado en Latin-1
    assert cli.main(["estado"]) == 1
    assert any("UTF-8" in m for m in _sin_traceback(caplog))


def test_bd_danada_da_un_mensaje_sin_traceback(entorno: Path, caplog: pytest.LogCaptureFixture) -> None:
    entorno.mkdir()
    (entorno / "deca.sqlite").write_bytes(b"esto no es una base de datos SQLite" * 100)
    assert cli.main(["migrate"]) == 1
    assert any("database" in m for m in _sin_traceback(caplog))


def test_pin_por_teclado_sin_terminal_da_un_mensaje_sin_traceback(
    entorno: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def sin_terminal(prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr(cli.getpass, "getpass", sin_terminal)
    assert cli.main(["crear-usuario", "--usuario", "admin", "--rol", "oficina"]) == 1
    assert any("--pin" in m for m in _sin_traceback(caplog))


def test_releer_tercero_inexistente_da_un_mensaje_sin_traceback(
    entorno: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert cli.main(["crear-usuario", "--usuario", "oficina", "--rol", "oficina", "--pin", "1234"]) == 0
    assert cli.main(["releer-tercero", "--usuario", "oficina", "--id", "999"]) == 1
    assert _sin_traceback(caplog)


def test_releer_tercero_sigue_con_el_resto_del_lote_si_uno_falla(
    entorno: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert cli.main(["crear-usuario", "--usuario", "oficina", "--rol", "oficina", "--pin", "1234"]) == 0
    assert cli.main(["releer-tercero", "--usuario", "oficina", "--id", "998", "999"]) == 1
    errores = _sin_traceback(caplog)
    assert any("998" in m for m in errores) and any("999" in m for m in errores)


def test_telegram_webhook_sin_conexion_no_dice_que_telegram_lo_rechazo(
    entorno: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si Telegram ni siquiera contestó, decir «Telegram rechazó el webhook» manda a buscar el fallo donde no está."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:token-de-pruebas")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s" * 32)
    with respx.mock() as router:
        router.post(url__regex=r".*/setWebhook$").mock(side_effect=httpx.ConnectError("sin red"))
        assert cli.main(["telegram-webhook"]) == 1
    errores = _sin_traceback(caplog)
    assert errores and not any("rechazó" in m for m in errores)


def test_crear_usuario_sin_pin_lo_pide_por_teclado(entorno: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    preguntas: list[str] = []
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": preguntas.append(prompt) or "4321")
    assert cli.main(["crear-usuario", "--usuario", "eva", "--rol", "conductor"]) == 0
    assert preguntas
    c = _bd(entorno)
    assert verify_pin("4321", c.execute("SELECT pin_hash FROM usuarios WHERE usuario = 'eva'").fetchone()[0])
    c.close()


@pytest.mark.parametrize("orden", [["vigilar"], ["telegram-cola"], ["releer-tercero", "--usuario", "ana", "--id", "1"]])
def test_crones_sin_bd_fallan_sin_crearla(
    entorno: Path, orden: list[str], caplog: pytest.LogCaptureFixture,
) -> None:
    """Con DATA_DIR mal puesto creaban una BD vacía y daban errores engañosos («no such table»)."""
    assert cli.main(orden) == 1
    assert not (entorno / "deca.sqlite").exists()
    assert "no existe o no está migrada" in caplog.text


def test_crones_con_bd_sin_migrar_fallan(entorno: Path, caplog: pytest.LogCaptureFixture) -> None:
    entorno.mkdir(parents=True)
    sqlite3.connect(entorno / "deca.sqlite").close()
    assert cli.main(["vigilar"]) == 1 and "no existe o no está migrada" in caplog.text


@pytest.mark.parametrize("puerto", ["0", "99999", "-1"])
def test_serve_con_puerto_fuera_de_rango_lo_dice(
    puerto: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Antes uvicorn salía con su código 3 y un traceback de OverflowError (y con 0, en un puerto al azar)."""
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: pytest.fail("no debía arrancar"))
    with pytest.raises(SystemExit) as e:
        cli.main(["serve", "--port", puerto])
    assert e.value.code == 2 and "entre 1 y 65535" in capsys.readouterr().err


def test_estado_avisa_si_deca_config_no_existe(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Antes se ignoraba en silencio. Solo `serve` y `estado` lo dicen: en Docker DECA_CONFIG viene fijada y el
    fichero no existe hasta pasar `configurar`; un aviso por cron y minuto sería ruido."""
    monkeypatch.setenv("DECA_CONFIG", str(entorno / "no-existe.env"))
    assert cli.main(["estado"]) == 0
    assert "no-existe.env" in caplog.text and "no existe" in caplog.text
    caplog.clear()
    assert cli.main(["vigilar"]) == 1 and "no-existe.env" not in caplog.text


def test_estado_no_avisa_si_deca_config_existe(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    entorno.mkdir(parents=True, exist_ok=True)
    (entorno / "deca.env").write_text("APP_NOMBRE=Prueba\n", encoding="utf-8")
    monkeypatch.setenv("DECA_CONFIG", str(entorno / "deca.env"))
    assert cli.main(["estado"]) == 0 and "DECA_CONFIG" not in caplog.text

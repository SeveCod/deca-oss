"""Alertas que salen de la máquina sin Telegram (latido a ``HEARTBEAT_URL``), copia completa diaria con
``BACKUP_EXTERNO_CERTIFICADO`` y restauración de los PDF públicos (audit-360 2026-12-11, hallazgos altos)."""

from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
import yaml
from pydantic import ValidationError

from deca import __main__ as cli
from deca.config import Settings
from deca.models import Deca
from deca.services import auditoria, decas, publicacion, vigilancia
from deca.services.tareas import ACCION_COPIA, ACCION_COPIA_COMPLETA, ACCION_TAREA_DIARIA
from deca.tiempo import ahora_utc, iso_utc

RAIZ = Path(__file__).parent.parent
LATIDO = "https://monitor.example.com/ping/token-secreto-del-monitor"


@pytest.fixture
def con_latido(settings: Settings) -> Settings:
    return settings.model_copy(update={"heartbeat_url": LATIDO})


@pytest.fixture
def monitor() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(LATIDO, name="latido").respond(200)
        yield mock


def _ejecutada(conn: sqlite3.Connection, *acciones: str) -> None:
    for accion in acciones:
        auditoria.registrar(conn, deca_id=None, accion=accion, usuario=None, antes=None, despues={})


def _primer_usuario(conn: sqlite3.Connection) -> None:
    """Las reglas de tareas cuentan desde el primer usuario (instalación nueva = un día de margen)."""
    from deca.services import fichas

    fichas.crear_usuario(conn, nombre="Oficina Ejemplo", usuario="oficina", pin="1357", rol="oficina")


# ---------------------------------------------------------------- latido


def test_sin_problemas_vigilar_manda_el_latido(conn: sqlite3.Connection, con_latido: Settings,
                                               monitor: respx.MockRouter) -> None:
    _primer_usuario(conn)
    _ejecutada(conn, ACCION_TAREA_DIARIA, ACCION_COPIA)
    vigilancia.vigilar(conn, con_latido)
    assert monitor["latido"].call_count == 1


def test_con_las_tareas_paradas_no_hay_latido_aunque_no_haya_telegram(
        conn: sqlite3.Connection, con_latido: Settings, monitor: respx.MockRouter) -> None:
    """El hallazgo: `tareas` parado no lo veía nadie. Sin latido, el monitor externo avisa; y sigue sin latir
    mientras dure (nivel), aunque el aviso ya conste como dado."""
    _primer_usuario(conn)
    t = ahora_utc() + timedelta(hours=vigilancia.HORAS_SIN_TAREA + 1)
    assert not con_latido.telegram_activo
    vigilancia.vigilar(conn, con_latido, t)
    vigilancia.vigilar(conn, con_latido, t + timedelta(minutes=5))
    assert monitor["latido"].call_count == 0


def test_los_reintentos_de_una_persona_no_cortan_el_latido(conn: sqlite3.Connection, con_latido: Settings,
                                                          monitor: respx.MockRouter,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    _primer_usuario(conn)
    _ejecutada(conn, ACCION_TAREA_DIARIA, ACCION_COPIA)
    monkeypatch.setitem(vigilancia._REGLAS, "reintentos", lambda c, a: "Celia ha abierto 3 borradores")
    vigilancia.vigilar(conn, con_latido)
    assert monitor["latido"].call_count == 1


def test_la_cola_de_telegram_parada_corta_el_latido(conn: sqlite3.Connection, con_latido: Settings,
                                                    monitor: respx.MockRouter) -> None:
    """Si solo falla telegram-cola (su línea de cron), los avisos se acumulan: antes no lo veía nadie."""
    _primer_usuario(conn)
    _ejecutada(conn, ACCION_TAREA_DIARIA, ACCION_COPIA)
    vencido = iso_utc(ahora_utc() - timedelta(minutes=vigilancia.ESPERA_MIN + 5))
    conn.execute("INSERT INTO notificaciones (chat_id, tipo, proximo_intento_en, creado_en)"
                 " VALUES ('1', 'generado', ?, ?)", (vencido, vencido))
    assert vigilancia.cola_parada(conn, ahora_utc()) is not None
    vigilancia.vigilar(conn, con_latido)
    assert monitor["latido"].call_count == 0
    conn.execute("UPDATE notificaciones SET proximo_intento_en = ?", (iso_utc(ahora_utc() + timedelta(minutes=5)),))
    assert vigilancia.cola_parada(conn, ahora_utc()) is None  # un reintento aplazado no es un atasco


def test_sin_heartbeat_url_no_hay_red(conn: sqlite3.Connection, settings: Settings) -> None:
    with respx.mock(assert_all_mocked=True):  # cualquier petición fallaría
        assert vigilancia.vigilar(conn, settings) == []


def test_el_latido_no_escribe_su_url_en_el_log(con_latido: Settings, monitor: respx.MockRouter,
                                               caplog: pytest.LogCaptureFixture) -> None:
    """La URL lleva el token del monitor; httpx registra cada petición con su URL a nivel INFO."""
    with caplog.at_level(logging.INFO):
        assert vigilancia.latir(con_latido)
    assert "token-secreto-del-monitor" not in caplog.text and "<HEARTBEAT_URL>" in caplog.text


def test_un_latido_fallido_va_al_log_sin_la_url(con_latido: Settings, caplog: pytest.LogCaptureFixture) -> None:
    with respx.mock() as mock:
        mock.get(LATIDO).respond(503)
        assert not vigilancia.latir(con_latido)
    assert "503" in caplog.text and "token-secreto-del-monitor" not in caplog.text


@pytest.mark.parametrize("url", ["monitor.example.com/ping/tok-123", "ftp://monitor.example.com/tok-123",
                                 "https:// tok-123", "https:///tok-123"])
def test_heartbeat_url_mala_no_arranca_ni_repite_el_token(url: str) -> None:
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None, heartbeat_url=url)
    assert "tok-123" not in str(e.value)


# ---------------------------------------------------------------- canal de alertas


def test_estado_dice_si_las_alertas_no_salen_de_la_maquina(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    assert cli.main(["estado"]) == 0
    salida = capsys.readouterr().out
    assert "alertas: ninguna (solo el log)" in salida and "copia_completa: no" in salida
    assert "Las alertas no salen de la máquina" in salida + caplog.text
    assert "solo se copia la BD" in salida + caplog.text
    monkeypatch.setenv("HEARTBEAT_URL", LATIDO)
    assert cli.main(["estado"]) == 0
    salida = capsys.readouterr().out
    assert "alertas: latido" in salida and "token-secreto-del-monitor" not in salida


# ---------------------------------------------------------------- copia completa


def test_la_copia_completa_solo_se_vigila_con_certificado(conn: sqlite3.Connection, settings: Settings,
                                                          tmp_path: Path) -> None:
    _primer_usuario(conn)  # instalación de hace 30 h; tarea y copia, recién hechas
    conn.execute("UPDATE usuarios SET creado_en = ?",
                 (iso_utc(ahora_utc() - timedelta(hours=vigilancia.HORAS_SIN_TAREA + 4)),))
    _ejecutada(conn, ACCION_TAREA_DIARIA, ACCION_COPIA)
    assert vigilancia.vigilar(conn, settings) == []  # sin certificado, la copia completa no cuenta
    con_cert = settings.model_copy(update={"backup_externo_certificado": str(tmp_path / "cert.pem")})
    seguro = {"telegram_bot_token": "123:ABC", "telegram_webhook_secret": "s", "telegram_oficina_chat_id": "1001"}
    with respx.mock(base_url="https://api.telegram.org/bot123:ABC") as api:
        api.post("/sendMessage").respond(json={"ok": True, "result": {}})
        mensajes = vigilancia.vigilar(conn, con_cert.model_copy(update=seguro))
    assert len(mensajes) == 1 and "copia completa" in mensajes[0]


@pytest.fixture
def certificado(tmp_path: Path) -> tuple[Path, Path]:
    if shutil.which("openssl") is None:
        pytest.skip("sin openssl")
    clave, cert = tmp_path / "clave.pem", tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=deca",
                    "-keyout", str(clave), "-out", str(cert)], check=True, capture_output=True)
    return clave, cert


@pytest.fixture
def entorno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SECRET_KEY", "clave-de-pruebas-suficientemente-larga")
    assert cli.main(["migrate"]) == 0
    return tmp_path / "data"


def test_backup_externo_sin_certificado_no_hace_nada(entorno: Path, tmp_path: Path) -> None:
    """El cron y el bucle de tareas la lanzan siempre: sin certificado sale bien y no deja nada."""
    assert cli.main(["backup-externo", "--destino", str(tmp_path / "externo")]) == 0
    assert not (tmp_path / "externo").exists()


def test_backup_externo_con_certificado_inexistente_falla(entorno: Path, tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKUP_EXTERNO_CERTIFICADO", str(tmp_path / "no-existe.pem"))
    assert cli.main(["backup-externo", "--destino", str(tmp_path / "externo")]) == 1


def test_backup_externo_usa_el_ajuste_y_deja_latido(entorno: Path, tmp_path: Path, certificado: tuple[Path, Path],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKUP_EXTERNO_CERTIFICADO", str(certificado[1]))
    assert cli.main(["backup-externo", "--destino", str(tmp_path / "externo")]) == 0
    assert [re.fullmatch(r"deca-completo-\d{8}-\d{6}\.tar\.gz\.p7m", f.name) is not None
            for f in (tmp_path / "externo").iterdir()] == [True]
    conn = sqlite3.connect(entorno / "deca.sqlite")
    conn.row_factory = sqlite3.Row
    assert vigilancia.ultima_ejecucion(conn, ACCION_COPIA_COMPLETA) is not None
    conn.close()


# ---------------------------------------------------------------- restaurar: PDF públicos


def test_republicar_rehace_los_pdf_publicos_desde_el_archivo(
        conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca]) -> None:
    """La copia completa no lleva ``data/public``: tras restaurarla, las URL de los QR en ruta tienen que abrir."""
    d = deca_generado()
    publico = publicacion.ruta_publica(settings, d.uuid_url)
    original = publico.read_bytes()
    publico.unlink()
    assert decas.republicar_activos(conn, settings) == (1, [])
    assert publico.read_bytes() == original and publico.stat().st_mode & 0o777 == 0o644


def test_republicar_no_publica_un_archivo_que_no_es_el_emitido(
        conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca]) -> None:
    d = deca_generado()
    publico = publicacion.ruta_publica(settings, d.uuid_url)
    publico.unlink()
    (settings.data_dir / (d.ruta_pdf or "")).write_bytes(b"%PDF-otro contenido")
    assert decas.republicar_activos(conn, settings) == (0, [d.id])
    assert not publico.exists()


# ---------------------------------------------------------------- despliegue


def test_compose_y_cron_lanzan_la_copia_completa_y_app_monta_las_copias() -> None:
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text("utf-8"))
    guion = "".join(compose["services"]["tareas"]["command"])
    assert "python -m deca backup-externo --destino /backups/externo" in guion
    assert "deca-backups:/backups" in compose["services"]["app"]["volumes"]
    cron = (RAIZ / "deploy" / "deca.cron").read_text("utf-8")
    assert re.search(r"^\d+ 3 \* \* \* deca .*-m deca backup-externo --destino \S+ >>", cron, re.MULTILINE)


@pytest.mark.parametrize(("orden", "accion"), [(["tarea-diaria"], ACCION_TAREA_DIARIA),
                                               (["backup", "--destino", "copias"], ACCION_COPIA)])
def test_una_vez_al_dia_no_repite_tras_reiniciar_el_bucle(entorno: Path, orden: list[str], accion: str) -> None:
    """El bucle de tareas de Docker perdía «ya hecho hoy» al reiniciar y repetía la tarea y la copia."""
    assert cli.main([*orden, "--una-vez-al-dia"]) == 0
    assert cli.main([*orden, "--una-vez-al-dia"]) == 0
    conn = sqlite3.connect(entorno / "deca.sqlite")
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = ?", (accion,)).fetchone()[0] == 1
    conn.close()
    if orden[0] == "tarea-diaria":  # (dos copias en el mismo segundo tendrían el mismo nombre)
        assert cli.main(orden) == 0  # sin la opción, se hace siempre (cron de systemd, a mano)


def test_el_bucle_de_compose_no_repite_las_tareas_del_dia() -> None:
    guion = "".join(yaml.safe_load((RAIZ / "docker-compose.yml").read_text("utf-8"))["services"]["tareas"]["command"])
    for orden in ("tarea-diaria", "backup --destino", "backup-externo --destino"):
        assert re.search(rf"python -m deca {orden}[^&]*--una-vez-al-dia &&", guion), orden


def test_backup_externo_una_vez_al_dia_no_repite(entorno: Path, tmp_path: Path, certificado: tuple[Path, Path],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKUP_EXTERNO_CERTIFICADO", str(certificado[1]))
    destino = tmp_path / "externo"
    assert cli.main(["backup-externo", "--destino", str(destino), "--una-vez-al-dia"]) == 0
    assert cli.main(["backup-externo", "--destino", str(destino), "--una-vez-al-dia"]) == 0
    conn = sqlite3.connect(entorno / "deca.sqlite")  # el fichero no sirve: dos en el mismo segundo se llaman igual
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = ?", (ACCION_COPIA_COMPLETA,)).fetchone()[0] == 1
    conn.close()


@pytest.mark.parametrize("respuesta", [503, httpx.ConnectError("caída")])
def test_la_app_caida_corta_el_latido(conn: sqlite3.Connection, con_latido: Settings, monitor: respx.MockRouter,
                                       respuesta: int | Exception) -> None:
    """Con la app parada el latido seguía llegando: el monitor de tareas no veía la app caída."""
    _primer_usuario(conn)
    _ejecutada(conn, ACCION_TAREA_DIARIA, ACCION_COPIA)
    con_app = con_latido.model_copy(update={"app_healthz_url": "http://app:8010/healthz"})
    ruta = monitor.get("http://app:8010/healthz")
    ruta.mock(side_effect=respuesta) if isinstance(respuesta, Exception) else ruta.respond(respuesta)
    assert vigilancia.app_caida(con_app) is not None
    vigilancia.vigilar(conn, con_app)
    assert monitor["latido"].call_count == 0
    ruta.respond(200)
    vigilancia.vigilar(conn, con_app)
    assert monitor["latido"].call_count == 1


def test_con_telegram_y_sin_latido_tambien_avisa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str],
                                                 caplog: pytest.LogCaptureFixture) -> None:
    """Telegram lo manda vigilar: si se para vigilar (o tareas), nadie avisa. Solo el latido externo lo ve."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s" * 32)
    assert cli.main(["estado"]) == 0
    texto = capsys.readouterr().out + caplog.text
    assert "alertas: telegram" in texto and "Sin HEARTBEAT_URL nadie avisa" in texto


def test_en_compose_vigilar_comprueba_la_app_por_la_red() -> None:
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text("utf-8"))
    assert compose["services"]["tareas"]["environment"]["APP_HEALTHZ_URL"] == "http://app:8010/healthz"


def test_estado_no_da_por_buena_la_copia_completa_sin_el_certificado(
        entorno: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture) -> None:
    """Tras perder el volumen de Docker la línea de configuración puede seguir y el certificado no."""
    monkeypatch.setenv("BACKUP_EXTERNO_CERTIFICADO", str(tmp_path / "perdido.pem"))
    capsys.readouterr()
    assert cli.main(["estado"]) == 0
    texto = capsys.readouterr().out + caplog.text
    assert "copia_completa: no (falta el certificado)" in texto and "No existe el certificado" in texto


def test_la_rafaga_de_errores_avisa_con_su_motivo(conn: sqlite3.Connection, con_latido: Settings,
                                                  monitor: respx.MockRouter) -> None:
    con_app = con_latido.model_copy(update={"app_healthz_url": "http://app:8010/healthz"})
    monitor.get("http://app:8010/healthz").respond(503, json={"ok": False, "motivo": "errores"})
    assert "está dando errores" in (vigilancia.app_caida(con_app) or "")
    monitor.get("http://app:8010/healthz").respond(503, json={"ok": False, "motivo": "bd"})
    assert "no responde (HTTP 503" in (vigilancia.app_caida(con_app) or "")

"""``python -m deca configurar``: asistente que escribe el fichero de configuración y crea el primer usuario."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

from deca import __main__ as cli
from deca import configurar
from deca.auth import verify_pin
from deca.config import Settings

BASICOS = ["--razon-social", "Transportes Ejemplo, S.L. (Sucursal nº 2) & Cía #1 'A'",
           "--nif", "b00000000", "--domicilio", "Rúa Ejemplo 7, 1º, 36999 Castrolán",
           "--base-url", "https://deca.example.com/", "--app-nombre", "DeCA Ejemplo"]


@pytest.fixture
def entorno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """cwd temporal (el fichero por defecto es ./.env), data_dir en tmp_path y PIN por entorno."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DECA_PIN_OFICINA", "246810")
    return tmp_path


def _env(entorno: Path) -> Path:
    return entorno / ".env"


def _usuarios(entorno: Path) -> list[sqlite3.Row]:
    c = sqlite3.connect(entorno / "data" / "deca.sqlite")
    c.row_factory = sqlite3.Row
    filas = c.execute("SELECT usuario, rol, pin_hash FROM usuarios").fetchall()
    c.close()
    return filas


def test_escribe_el_fichero_600_y_settings_lo_lee_igual(entorno: Path) -> None:
    assert cli.main(["configurar", *BASICOS]) == 0
    ruta = _env(entorno)
    assert ruta.stat().st_mode & 0o777 == 0o600
    s = Settings(_env_file=ruta)
    assert s.empresa_razon_social == "Transportes Ejemplo, S.L. (Sucursal nº 2) & Cía #1 'A'"
    assert s.empresa_nif == "B00000000"  # normalizado
    assert s.empresa_domicilio == "Rúa Ejemplo 7, 1º, 36999 Castrolán"
    assert s.base_url == "https://deca.example.com"  # sin barra final
    assert s.app_nombre == "DeCA Ejemplo"
    assert s.empresa_completa


def test_crea_el_primer_usuario_de_oficina_y_la_segunda_pasada_no_falla(entorno: Path) -> None:
    assert cli.main(["configurar", *BASICOS]) == 0
    filas = _usuarios(entorno)
    assert [(f["usuario"], f["rol"]) for f in filas] == [("oficina", "oficina")]
    assert verify_pin("246810", filas[0]["pin_hash"])
    assert cli.main(["configurar"]) == 0  # todo configurado: conserva y no duplica el usuario
    assert len(_usuarios(entorno)) == 1


@pytest.mark.parametrize("malo", ['Comillas "dobles"', "Dólar $HOME", "Barra \\n", "Salto\nde línea", "Tilde `x`"])
def test_rechaza_lo_que_no_se_puede_escribir_sin_ambiguedad(entorno: Path, malo: str) -> None:
    args = list(BASICOS)
    args[1] = malo
    assert cli.main(["configurar", *args]) == 1
    assert not _env(entorno).exists()


@pytest.mark.parametrize("nif", ["12345678Z", "x1234567l", "B00000000", "b-00000000", "B 0000000 0"])
def test_nif_validos(nif: str) -> None:
    assert configurar.validar_nif(nif) == nif.upper().replace("-", "").replace(" ", "")


@pytest.mark.parametrize("nif", ["12345678A", "X1234567A", "B00000001", "B0000000", "ABC", "", "Q0000000A0"])
def test_nif_invalidos(nif: str) -> None:
    with pytest.raises(configurar.ConfigError):
        configurar.validar_nif(nif)


def test_base_url_tiene_que_ser_http(entorno: Path) -> None:
    args = list(BASICOS)
    args[args.index("--base-url") + 1] = "deca.example.com"
    assert cli.main(["configurar", *args]) == 1


def test_conserva_claves_ajenas_y_comentarios_tal_cual(entorno: Path) -> None:
    ruta = _env(entorno)
    ruta.write_text("# mi configuración\nALBARAN_DECA_PAPEL_REGEX=^\\s*GP[XYZ]\\s*/\\s*\\d|<alb\\s+alb=\n"
                    "EMPRESA_NIF=PENDIENTE\nOPENROUTER_MODEL=google/otro\n", encoding="utf-8")
    assert cli.main(["configurar", *BASICOS]) == 0
    texto = ruta.read_text(encoding="utf-8")
    assert "# mi configuración\nALBARAN_DECA_PAPEL_REGEX=^\\s*GP[XYZ]\\s*/\\s*\\d|<alb\\s+alb=\n" in texto
    assert "OPENROUTER_MODEL=google/otro\n" in texto
    assert texto.count("EMPRESA_NIF=") == 1
    s = Settings(_env_file=ruta)
    assert s.albaran_deca_papel_regex == r"^\s*GP[XYZ]\s*/\s*\d|<alb\s+alb="
    assert s.empresa_nif == "B00000000"


def test_no_sobrescribe_un_valor_existente_sin_forzar(entorno: Path) -> None:
    assert cli.main(["configurar", *BASICOS]) == 0
    otro = list(BASICOS)
    otro[otro.index("--nif") + 1] = "12345678Z"
    assert cli.main(["configurar", *otro]) == 1
    assert Settings(_env_file=_env(entorno)).empresa_nif == "B00000000"
    assert cli.main(["configurar", "--forzar", *otro]) == 0
    assert Settings(_env_file=_env(entorno)).empresa_nif == "12345678Z"


def test_faltan_datos_obligatorios_sin_terminal(entorno: Path) -> None:
    assert cli.main(["configurar", "--nif", "B00000000"]) == 1
    assert not _env(entorno).exists()


def test_no_cambia_el_usuario_del_bot_sin_forzar(entorno: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:token-de-prueba")
    assert cli.main(["configurar", *BASICOS, "--telegram-usuario", "EjemploDecaBot"]) == 0
    assert cli.main(["configurar", *BASICOS, "--telegram-usuario", "OtroDecaBot"]) == 1
    assert Settings(_env_file=_env(entorno)).telegram_bot_username == "EjemploDecaBot"
    assert cli.main(["configurar", *BASICOS, "--telegram-usuario", "@EjemploDecaBot"]) == 0  # el mismo: sin cambio
    assert cli.main(["configurar", "--forzar", *BASICOS, "--telegram-usuario", "OtroDecaBot"]) == 0
    assert Settings(_env_file=_env(entorno)).telegram_bot_username == "OtroDecaBot"


def test_los_secretos_vienen_del_entorno_y_no_se_registran(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secreto-de-prueba")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:token-secreto-de-prueba")
    with caplog.at_level(logging.DEBUG):
        assert cli.main(["configurar", *BASICOS, "--telegram-usuario", "EjemploDecaBot"]) == 0
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    s = Settings(_env_file=_env(entorno))
    assert s.openrouter_api_key == "sk-or-secreto-de-prueba"
    assert s.telegram_bot_token == "123456:token-secreto-de-prueba"
    assert s.telegram_bot_username == "EjemploDecaBot"
    secreto = s.telegram_webhook_secret
    assert len(secreto) >= 32 and all(c.isalnum() or c in "_-" for c in secreto)  # juego de Telegram
    for v in ("sk-or-secreto-de-prueba", "token-secreto-de-prueba", secreto, "246810"):
        assert v not in caplog.text
    assert cli.main(["configurar"]) == 0  # el secreto del webhook se conserva
    assert Settings(_env_file=_env(entorno)).telegram_webhook_secret == secreto


def test_los_secretos_no_se_aceptan_como_argumento() -> None:
    parser = cli.construir_parser()
    for flag in ("--openrouter-api-key", "--telegram-token", "--pin"):
        with pytest.raises(SystemExit):
            parser.parse_args(["configurar", flag, "x"])


def test_interactivo_pregunta_lo_que_falta_y_oculta_los_secretos(entorno: Path) -> None:
    preguntas: list[str] = []
    respuestas = iter(["Transportes Ejemplo S.L.", "B00000000", "Calle Ejemplo 1", "", "", "@EjemploDecaBot"])
    secretos = iter(["sk-or-tecleada", "123:tok", "135790", "135790"])

    def preguntar(texto: str) -> str:
        preguntas.append(texto)
        return next(respuestas)

    args = cli.construir_parser().parse_args(["configurar"])
    rc = configurar.ejecutar(args, preguntar=preguntar, preguntar_secreto=lambda _t: next(secretos),
                             interactivo=True, entorno={})
    assert rc == 0
    s = Settings(_env_file=_env(entorno))
    assert (s.empresa_razon_social, s.empresa_nif, s.empresa_domicilio) == (
        "Transportes Ejemplo S.L.", "B00000000", "Calle Ejemplo 1")
    assert s.base_url == "http://127.0.0.1:8010" and s.app_nombre == "DeCA"  # vacío = valor por defecto
    assert s.openrouter_api_key == "sk-or-tecleada" and s.telegram_bot_username == "EjemploDecaBot"
    assert verify_pin("135790", _usuarios(entorno)[0]["pin_hash"])
    assert not any("sk-or" in p or "tok" in p for p in preguntas)


def test_interactivo_conserva_lo_existente_sin_preguntarlo(entorno: Path) -> None:
    assert cli.main(["configurar", *BASICOS]) == 0
    preguntas: list[str] = []

    def preguntar(texto: str) -> str:
        preguntas.append(texto)
        return ""

    args = cli.construir_parser().parse_args(["configurar"])
    assert configurar.ejecutar(args, preguntar=preguntar, preguntar_secreto=lambda _t: "",
                               interactivo=True, entorno={}) == 0
    assert not any("NIF" in p or "Razón social" in p for p in preguntas)
    assert Settings(_env_file=_env(entorno)).empresa_nif == "B00000000"


def test_deca_config_es_un_fichero_adicional_que_gana_a_dot_env(
    entorno: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """En Docker el asistente escribe en el volumen (``DECA_CONFIG=/data/deca.env``) y la app lo lee."""
    (entorno / ".env").write_text("EMPRESA_NIF=PENDIENTE\nAPP_NOMBRE=Desde dot env\n", encoding="utf-8")
    extra = entorno / "data" / "deca.env"
    monkeypatch.setenv("DECA_CONFIG", str(extra))
    assert cli.main(["configurar", *BASICOS]) == 0
    assert extra.exists() and extra.stat().st_mode & 0o777 == 0o600
    s = Settings()
    assert s.empresa_nif == "B00000000" and s.app_nombre == "DeCA Ejemplo"


def test_avisa_si_una_variable_de_entorno_pisa_lo_escrito(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("EMPRESA_NIF", "PENDIENTE")
    with caplog.at_level(logging.WARNING):
        assert cli.main(["configurar", *BASICOS]) == 0
    assert "EMPRESA_NIF" in caplog.text


@pytest.mark.parametrize("corte", [EOFError, KeyboardInterrupt])
def test_cancelar_con_ctrl_d_o_ctrl_c_sale_limpio_sin_escribir(entorno: Path, corte: type[BaseException]) -> None:
    def preguntar(_t: str) -> str:
        raise corte

    args = cli.construir_parser().parse_args(["configurar"])
    assert configurar.ejecutar(args, preguntar=preguntar, preguntar_secreto=preguntar, interactivo=True,
                               entorno={}) == 1
    assert not _env(entorno).exists()


def test_interactivo_no_copia_en_silencio_los_secretos_del_entorno(entorno: Path) -> None:
    """Con terminal, una clave que el usuario tenga en su shell no acaba escrita en el fichero sin preguntar."""
    args = cli.construir_parser().parse_args(["configurar", *BASICOS])
    assert configurar.ejecutar(args, preguntar=lambda _t: "", preguntar_secreto=lambda _t: "", interactivo=True,
                               entorno={"OPENROUTER_API_KEY": "sk-or-de-la-shell", "TELEGRAM_BOT_TOKEN": "1:shell",
                                        "DECA_PIN_OFICINA": "246810"}) == 0
    texto = _env(entorno).read_text(encoding="utf-8")
    assert "sk-or-de-la-shell" not in texto and "1:shell" not in texto


def test_nif_se_normaliza_como_en_las_fichas() -> None:
    """Mismo criterio que ``models.normalizar_nif``: sin espacios, guiones ni puntos."""
    assert configurar.validar_nif("12.345.678-z") == "12345678Z"


def test_env_distinto_de_deca_config_se_rechaza(entorno: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``Settings`` carga siempre ``DECA_CONFIG``: escribir en otro fichero dejaría la BD y el usuario de oficina
    en el ``DATA_DIR`` de aquel. Se rechaza antes de escribir nada."""
    otro = entorno / "otro.env"
    monkeypatch.setenv("DECA_CONFIG", str(entorno / "deca.env"))
    assert cli.main(["configurar", *BASICOS, "--env", str(otro)]) == 1
    assert not otro.exists() and not (entorno / "deca.env").exists()


def test_env_igual_a_deca_config_vale(entorno: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DECA_CONFIG", str(entorno / "deca.env"))
    assert cli.main(["configurar", *BASICOS, "--env", "deca.env"]) == 0
    assert (entorno / "deca.env").exists()


# ---------------------------------------------------------------- BASE_URL de ejemplo (127.0.0.1)

def _con_env_de_ejemplo(entorno: Path) -> None:
    """Como INSTALL: se parte de una copia del ejemplo de entorno, que trae BASE_URL local."""
    _env(entorno).write_text('BASE_URL="http://127.0.0.1:8010"\n', encoding="utf-8")


def test_base_url_local_del_ejemplo_se_cambia_sin_forzar(entorno: Path) -> None:
    _con_env_de_ejemplo(entorno)
    assert cli.main(["configurar", *BASICOS]) == 0
    assert Settings(_env_file=_env(entorno)).base_url == "https://deca.example.com"


def test_base_url_local_del_ejemplo_se_pregunta(entorno: Path) -> None:
    _con_env_de_ejemplo(entorno)
    preguntas: list[str] = []

    secretos = iter(["", "", "135790", "135790"])  # sin OpenRouter ni Telegram; PIN de oficina dos veces

    def preguntar(texto: str) -> str:
        preguntas.append(texto)
        return "https://deca.example.com" if "URL" in texto else "Dato de ejemplo"

    args = cli.construir_parser().parse_args(["configurar", "--nif", "b00000000"])
    assert configurar.ejecutar(args, preguntar=preguntar, preguntar_secreto=lambda _t: next(secretos),
                               interactivo=True, entorno={}) == 0
    assert any("URL pública" in p for p in preguntas)
    assert Settings(_env_file=_env(entorno)).base_url == "https://deca.example.com"


def test_base_url_local_avisa_al_terminar(entorno: Path, caplog: pytest.LogCaptureFixture) -> None:
    _con_env_de_ejemplo(entorno)
    sin_url = [a for i, a in enumerate(BASICOS) if "--base-url" not in (a, BASICOS[i - 1] if i else "")]
    with caplog.at_level(logging.WARNING, logger="deca.configurar"):
        assert cli.main(["configurar", *sin_url]) == 0
    assert any("BASE_URL es http://127.0.0.1:8010" in r.getMessage() for r in caplog.records)


def test_base_url_con_ruta_no_se_escribe(entorno: Path) -> None:
    otro = list(BASICOS)
    otro[otro.index("--base-url") + 1] = "https://deca.example.com/app"
    assert cli.main(["configurar", *otro]) == 1
    assert not _env(entorno).exists() or "/app" not in _env(entorno).read_text(encoding="utf-8")


@pytest.mark.parametrize("pin", ["12", "abcd", "1234567890123"])
def test_pin_no_valido_no_escribe_nada(entorno: Path, monkeypatch: pytest.MonkeyPatch, pin: str) -> None:
    """Antes guardaba la configuración y luego fallaba al crear la oficina: quedaba a medias."""
    monkeypatch.setenv("DECA_PIN_OFICINA", pin)
    assert cli.main(["configurar", *BASICOS]) == 1
    assert not _env(entorno).exists()


def test_pin_no_coincide_no_escribe_nada(entorno: Path) -> None:
    args = cli.construir_parser().parse_args(["configurar", *BASICOS])
    secretos = iter(["", "", "135790", "999999", "135790", "888888", "135790", "777777"])
    assert configurar.ejecutar(args, preguntar=lambda _t: "", preguntar_secreto=lambda _t: next(secretos),
                               interactivo=True, entorno={}) == 1
    assert not _env(entorno).exists()


def test_con_oficina_ya_creada_no_pide_pin(entorno: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.main(["configurar", *BASICOS]) == 0
    monkeypatch.delenv("DECA_PIN_OFICINA")
    assert cli.main(["configurar", *BASICOS[:-1], "Otra", "--forzar"]) == 0
    assert Settings(_env_file=_env(entorno)).app_nombre == "Otra"

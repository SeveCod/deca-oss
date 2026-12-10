"""Secretos opcionales: vacíos = función apagada; si se ponen, con 32 caracteres o más (se adivinan por fuerza
bruta)."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from deca import __main__ as cli
from deca.config import Settings

LARGO = "x" * 32


@pytest.mark.parametrize("campo", ["telegram_webhook_secret", "deca_export_token"])
def test_secreto_corto_se_rechaza(campo: str) -> None:
    with pytest.raises(ValidationError, match=campo):
        Settings(_env_file=None, **{campo: "corto-de-31-caracteres-xxxxxxxx"})


@pytest.mark.parametrize("campo", ["telegram_webhook_secret", "deca_export_token"])
@pytest.mark.parametrize("valor", ["", LARGO])
def test_secreto_vacio_o_largo_vale(campo: str, valor: str) -> None:
    assert getattr(Settings(_env_file=None, **{campo: valor}), campo) == valor


@pytest.fixture
def entorno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def test_un_comando_con_secreto_corto_sale_con_1_y_nombra_la_variable(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DECA_EXPORT_TOKEN", "corto")
    with caplog.at_level(logging.ERROR):
        assert cli.main(["migrate"]) == 1
    assert "DECA_EXPORT_TOKEN" in caplog.text.upper()
    assert "Traceback" not in caplog.text


def test_la_ayuda_funciona_aunque_la_configuracion_este_mal(
    entorno: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DECA_EXPORT_TOKEN", "corto")
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0


def test_configurar_repara_un_secreto_del_webhook_corto(entorno: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (entorno / ".env").write_text(
        'EMPRESA_RAZON_SOCIAL="Transportes Ejemplo S.L."\nEMPRESA_NIF="B00000000"\nEMPRESA_DOMICILIO="Calle 1"\n'
        'TELEGRAM_BOT_TOKEN="1:abc"\nTELEGRAM_BOT_USERNAME="EjemploDecaBot"\nTELEGRAM_WEBHOOK_SECRET="corto"\n',
        encoding="utf-8")
    monkeypatch.setenv("DECA_PIN_OFICINA", "246810")
    assert cli.main(["configurar"]) == 0
    assert len(Settings(_env_file=entorno / ".env").telegram_webhook_secret) >= 32


@pytest.mark.parametrize("malo", ["/" + "x" * 40, "+" * 40, "x" * 31 + "="])
def test_secreto_del_webhook_solo_con_el_juego_de_telegram(malo: str) -> None:
    """Telegram solo admite A-Z, a-z, 0-9, «_» y «-» en ``secret_token``; con otro carácter el webhook nunca casa."""
    with pytest.raises(ValidationError, match="telegram_webhook_secret"):
        Settings(_env_file=None, telegram_webhook_secret=malo)


def test_el_token_de_exportacion_admite_cualquier_caracter() -> None:
    valor = "/+=" + "x" * 40
    assert Settings(_env_file=None, deca_export_token=valor).deca_export_token == valor


@pytest.mark.parametrize(("campo", "minimo"), [("dias_entrega_automatica", 7), ("meses_retencion", 12)])
def test_plazos_legales_tienen_suelo(campo: str, minimo: int) -> None:
    """Res. DGTCF 3º.5 (URL activa al menos 7 días) y art. 9 Orden FOM/2861/2012 (conservar un año): un valor
    menor, o 0, haría que la tarea diaria retire o purgue antes de plazo (con 0, todo el archivo)."""
    for malo in (minimo - 1, 0, -1):
        with pytest.raises(ValidationError, match=campo):
            Settings(_env_file=None, **{campo: malo})
    assert getattr(Settings(_env_file=None, **{campo: minimo}), campo) == minimo


def test_escritura_atomica_no_deja_temporales_si_falla(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un fallo a mitad (disco lleno, rename) no deja el temporal con el secreto al lado del fichero."""
    from deca import config

    def falla(*_a: object) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(config.os, "replace", falla)
    with pytest.raises(OSError):
        config.escribir_privado(tmp_path / "deca.env", "SECRETO=1\n")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("token, secreto, activo", [
    ("1:token", "s" * 32, True), ("", "s" * 32, False), ("1:token", "", False), ("1:token", "   ", False),
])
def test_el_bot_necesita_token_y_secreto(token: str, secreto: str, activo: bool) -> None:
    s = Settings(_env_file=None, telegram_bot_token=token, telegram_webhook_secret=secreto)
    assert s.telegram_activo is activo

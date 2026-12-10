"""Ajustes que, mal puestos, fallaban tarde o en silencio: ahora la app no arranca y nombra la variable (una zona
inexistente daba un traceback en la tarea diaria; una URL base mala quedaba impresa en PDF ya emitidos; un plazo 0
dejaba sin sesión o sin lectura sin decir por qué)."""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from deca.config import Settings


@pytest.mark.parametrize("campo, valor", [
    ("zona_horaria", "Mars/Base"),
    ("base_url", "notaurl"),
    ("base_url", "https://deca.example.com:abc"),
    ("openrouter_base_url", "http://[::1"),
    ("telegram_api_base", "api.telegram.org"),
    ("sesion_dias", 0),
    ("openrouter_timeout_s", 0),
    ("openrouter_timeout_principal_s", 0),
    ("openrouter_presupuesto_s", -1),
    ("importacion_timeout_s", 0),
    ("telegram_timeout_s", -1),
])
def test_valor_invalido_no_arranca(campo: str, valor: object) -> None:
    with pytest.raises(ValidationError, match=campo):
        Settings(_env_file=None, **{campo: valor})


@pytest.mark.parametrize("campo, valor", [
    ("zona_horaria", "Atlantic/Canary"),
    ("base_url", "https://deca.example.com"),
    ("base_url", "http://127.0.0.1:8010"),
    ("openrouter_base_url", "https://openrouter.test/api/v1"),
    ("sesion_dias", 1),
    ("importacion_timeout_s", 0.5),
])
def test_valor_valido_se_acepta(campo: str, valor: object) -> None:
    assert getattr(Settings(_env_file=None, **{campo: valor}), campo) == valor


def test_precedencia_entorno_decaconfig_y_fichero_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CONFIGURACION: el entorno gana a ``DECA_CONFIG`` y este al fichero de la carpeta de trabajo."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("APP_NOMBRE=local\nOFICINA_TELEFONO=600000001\nEXTRACCION_PISTAS=x\n")
    extra = tmp_path / "deca.env"
    extra.write_text("APP_NOMBRE=extra\nOFICINA_TELEFONO=600000002\n")
    monkeypatch.setenv("DECA_CONFIG", str(extra))
    monkeypatch.setenv("APP_NOMBRE", "entorno")
    s = Settings()
    assert (s.app_nombre, s.oficina_telefono, s.extraccion_pistas) == ("entorno", "600000002", "x")


def test_el_lector_solo_sustituye_llaves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CASA", "/h")
    (tmp_path / ".env").write_text("EXTRACCION_PISTAS=a$CASA b ${CASA} c$\n")
    assert Settings().extraccion_pistas == "a$CASA b /h c$"


def test_secret_key_corta_no_arranca() -> None:
    with pytest.raises(ValidationError, match="secret_key"):
        Settings(_env_file=None, secret_key="corta")


@pytest.mark.parametrize("campo, valor", [
    ("coherencia_umbral_similitud", 5), ("coherencia_umbral_similitud", -1), ("telegram_oficina_espera_min", -3),
    ("originales_max", -1), ("peso_max_carga_kg", -5), ("peso_max_carga_kg", 0),
])
def test_valores_fuera_de_rango_no_arrancan(campo: str, valor: float) -> None:
    """Umbral entre 0 y 1 (CONFIGURACION); un peso máximo negativo avisaba en todas las líneas."""
    with pytest.raises(ValidationError, match=campo):
        Settings(_env_file=None, **{campo: valor})


@pytest.mark.parametrize("url", ["https://deca.example.com/app", "https://deca.example.com/?a=1",
                                 "https://deca.example.com?", "https://deca.example.com#"])
def test_base_url_es_un_origen_sin_ruta(url: str) -> None:
    """Las rutas viven en la raíz y el 403 de otro origen compara con ``Origin``, que nunca lleva ruta."""
    with pytest.raises(ValidationError, match="base_url"):
        Settings(_env_file=None, base_url=url)
    assert Settings(_env_file=None, base_url="https://deca.example.com/").base_url
    assert Settings(_env_file=None, openrouter_base_url="https://openrouter.ai/api/v1").openrouter_base_url


def test_deca_config_que_no_existe_avisa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Antes se ignoraba en silencio: la app arrancaba con los valores por defecto sin decir por qué."""
    monkeypatch.setenv("DECA_CONFIG", str(tmp_path / "no-existe.env"))
    Settings()
    assert "no-existe.env" in caplog.text and "no existe" in caplog.text


def test_deca_config_que_existe_no_avisa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    fichero = tmp_path / "deca.env"
    fichero.write_text("APP_NOMBRE=Prueba\n", encoding="utf-8")
    monkeypatch.setenv("DECA_CONFIG", str(fichero))
    assert Settings().app_nombre == "Prueba" and "DECA_CONFIG" not in caplog.text

"""El nº de albarán leído se normaliza: el modelo lee «1 / 84992» donde el albarán dice «1/84992»."""
from __future__ import annotations

import pytest
from conftest import REGEX_DECA_PAPEL
from pydantic import ValidationError

from deca.config import Settings
from deca.extraccion import ExtraccionResult
from deca.extraccion.esquema import CampoExtraido
from deca.services import captura


def _lectura(albaran: str | None) -> ExtraccionResult:
    res = ExtraccionResult.vacio()
    res.numero_albaran = CampoExtraido(valor=albaran, confianza="alta")
    return res


@pytest.mark.parametrize("leido, esperado", [
    ("1 / 84992", "1/84992"),
    ("1/84992", "1/84992"),
    ("  GPX / 293515 ", "GPX/293515"),
    ("GPY/ 7", "GPY/7"),
    ("AB 12", "AB 12"),  # solo se tocan los espacios alrededor de la barra
    ("   ", None),
    (None, None),
])
def test_numero_albaran_normalizado(leido: str | None, esperado: str | None) -> None:
    res = _lectura(leido)
    assert captura.envio_de_lectura(res, foto_id=1).numero_albaran == esperado


@pytest.fixture
def con_regla(settings: Settings) -> Settings:
    return settings.model_copy(update={"albaran_deca_papel_regex": REGEX_DECA_PAPEL})


def test_albaran_deca_papel_con_espacios_sigue_casando(con_regla: Settings) -> None:
    assert captura.es_albaran_deca_papel(con_regla, _lectura("GPX / 293515"))


@pytest.mark.parametrize("numero, papel", [
    ("GPX/100004", True), ("gpy/200002", True), ("GPZ/300008", True),  # las tres series del cargador
    ("GPA/1", False), ("1/84992", False), (None, False),
])
def test_series_deca_papel(con_regla: Settings, numero: str | None, papel: bool) -> None:
    assert captura.es_albaran_deca_papel(con_regla, _lectura(numero)) is papel


@pytest.mark.parametrize("regex", ["", "   "])
def test_sin_regex_la_regla_no_existe(settings: Settings, regex: str) -> None:
    """Instalación nueva: ningún albarán vale como DeCA en papel (un patrón vacío casaría con todo)."""
    sin_regla = settings.model_copy(update={"albaran_deca_papel_regex": regex})
    assert sin_regla.deca_papel is None
    assert not captura.es_albaran_deca_papel(sin_regla, _lectura("GPX/100004"))


def test_regex_invalido_falla_al_arrancar() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, albaran_deca_papel_regex="GPX/(")

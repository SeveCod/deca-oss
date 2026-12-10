"""Una variable opcional vacía en el .env (``PESO_MAX_CARGA_KG=``) no impide arrancar: vale «sin definir»."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from deca.config import Settings


def test_peso_max_vacio_equivale_a_sin_definir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PESO_MAX_CARGA_KG", "")
    assert Settings(_env_file=None).peso_max_carga_kg is None


def test_peso_max_con_valor_se_respeta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PESO_MAX_CARGA_KG", "26000")
    assert Settings(_env_file=None).peso_max_carga_kg == 26000.0


def test_otra_variable_numerica_vacia_impide_arrancar(monkeypatch: pytest.MonkeyPatch) -> None:
    """CONFIGURACION.md: salvo ``PESO_MAX_CARGA_KG``, una numérica vacía no arranca (hay que comentarla)."""
    monkeypatch.setenv("SESION_DIAS", "")
    with pytest.raises(ValidationError, match="sesion_dias"):
        Settings(_env_file=None)

"""El repositorio público no versiona artefactos de herramientas locales (rutas y nombres de la máquina de quien
lo desarrolla). Sin checkout de git (p. ej. dentro de la imagen) no hay nada que comprobar."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).parent.parent


@pytest.mark.skipif(not (RAIZ / ".git").exists() or shutil.which("git") is None, reason="sin checkout de git")
def test_no_se_versiona_nada_de_dot_claude() -> None:
    versionados = subprocess.run(
        ["git", "ls-files", ".claude"], cwd=RAIZ, capture_output=True, text=True, check=True
    ).stdout.split()
    assert not versionados, f"ficheros de herramientas locales en el repo: {versionados}"


_RUTA_LOCAL = re.compile(r"/Users/[A-Za-z]|/home/[a-z][\w-]*/|/private/(?:tmp|var)/")


@pytest.mark.skipif(not (RAIZ / ".git").exists() or shutil.which("git") is None, reason="sin checkout de git")
def test_ningun_fichero_versionado_lleva_rutas_de_una_maquina() -> None:
    ficheros = subprocess.run(["git", "ls-files"], cwd=RAIZ, capture_output=True, text=True, check=True).stdout.split()
    con_ruta = []
    for nombre in ficheros:
        try:
            texto = (RAIZ / nombre).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        if _RUTA_LOCAL.search(texto):
            con_ruta.append(nombre)
    assert not con_ruta, f"rutas locales en: {con_ruta}"

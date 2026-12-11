"""``deploy/deploy.sh`` con los comandos del sistema simulados: la copia de la BD va antes de actualizar el código,
si falla no se toca nada, y un fallo tras el pull dice cómo volver a la versión anterior."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
PREVIO = "a" * 40


def _ejecutable(ruta: Path, cuerpo: str) -> None:
    ruta.write_text("#!/usr/bin/env bash\n" + cuerpo, encoding="utf-8")
    ruta.chmod(ruta.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def entorno(tmp_path: Path) -> dict[str, Path]:
    if shutil.which("bash") is None:
        pytest.skip("sin bash")
    app, binarios, registro = tmp_path / "app", tmp_path / "bin", tmp_path / "registro.txt"
    (app / ".venv" / "bin").mkdir(parents=True)
    (app / ".git").mkdir()
    binarios.mkdir()
    bd = tmp_path / "datos" / "deca.sqlite"
    bd.parent.mkdir()
    bd.write_bytes(b"")
    # Solo para el test: deploy.sh exige root y aquí no lo somos
    guion = (RAIZ / "deploy" / "deploy.sh").read_text(encoding="utf-8").replace("$EUID -ne 0", "1 -eq 0")
    (tmp_path / "deploy.sh").write_text(guion, encoding="utf-8")
    log = f'echo "$(basename "$0") $*" >> {registro}\n'
    _ejecutable(binarios / "sudo", 'shift 2\nexec "$@"\n')  # sudo -u USUARIO …
    _ejecutable(binarios / "git", log + f'[[ "$*" == *rev-parse* ]] && echo {PREVIO}\nexit 0\n')
    _ejecutable(binarios / "systemctl", log)
    _ejecutable(binarios / "install", log)
    _ejecutable(binarios / "curl", "echo ok\n")
    _ejecutable(binarios / "sleep", "exit 0\n")
    # Dueño del .git simulado (DUENO_GIT): el resultado no depende de quién ejecute la suite
    _ejecutable(binarios / "ls", 'echo "drwxr-xr-x 2 ${DUENO_GIT:-root} grupo 64 dic 10 12:00 ${@: -1}"\n')
    _ejecutable(app / ".venv" / "bin" / "pip", log)
    _ejecutable(app / ".venv" / "bin" / "python", log + f'echo "DECA_CONFIG=$DECA_CONFIG" >> {registro}\n' + f"""
if [[ "$1" == "-c" ]]; then echo {bd}; exit 0; fi
[[ "$*" == *"$FALLA"* ]] && exit 1
exit 0
""")
    return {"app": app, "bin": binarios, "registro": registro, "guion": tmp_path / "deploy.sh"}


def _desplegar(e: dict[str, Path], falla: str = "nada-falla",
               dueno: str = "root") -> tuple[subprocess.CompletedProcess[str], list[str]]:
    env = {**os.environ, "PATH": f"{e['bin']}:{os.environ['PATH']}", "DECA_APP_DIR": str(e["app"]),
           "DECA_BACKUP_DIR": str(e["app"] / "backups"), "FALLA": falla, "DUENO_GIT": dueno}
    r = subprocess.run(["bash", str(e["guion"])], env=env, capture_output=True, text=True, timeout=60)
    pasos = e["registro"].read_text(encoding="utf-8").splitlines() if e["registro"].exists() else []
    return r, pasos


def _indice(pasos: list[str], texto: str) -> int:
    return next(i for i, p in enumerate(pasos) if texto in p)


def test_la_copia_va_antes_de_actualizar_el_codigo(entorno: dict[str, Path]) -> None:
    r, pasos = _desplegar(entorno)
    assert r.returncode == 0, r.stderr
    assert _indice(pasos, "-m deca backup") < _indice(pasos, "pull --ff-only") < _indice(pasos, "-m deca migrate")


def test_si_la_copia_falla_no_se_toca_el_codigo(entorno: dict[str, Path]) -> None:
    r, pasos = _desplegar(entorno, falla="backup")
    assert r.returncode != 0
    assert not any("pull" in p for p in pasos) and not any("migrate" in p for p in pasos)


def test_un_fallo_tras_el_pull_explica_como_volver(entorno: dict[str, Path]) -> None:
    r, _ = _desplegar(entorno, falla="migrate")
    assert r.returncode != 0
    assert f"reset --hard {PREVIO}" in r.stderr


def test_con_data_dir_relativo_copia_aunque_se_lance_desde_otro_directorio(
    entorno: dict[str, Path], tmp_path: Path
) -> None:
    """Con el DATA_DIR por defecto (``data``, relativo) la ruta de la BD tiene que salir absoluta: root lanza el
    guion desde cualquier directorio y, con la ruta relativa, no encontraba la BD y desplegaba sin copia."""
    falso = tmp_path / "falso" / "deca"
    falso.mkdir(parents=True)
    (falso / "__init__.py").write_text("", encoding="utf-8")
    (falso / "config.py").write_text(
        "from pathlib import Path\nclass Settings:\n    db_path = Path('data/deca.sqlite')\n", encoding="utf-8")
    (entorno["app"] / "data").mkdir()
    (entorno["app"] / "data" / "deca.sqlite").write_bytes(b"")
    python = entorno["app"] / ".venv" / "bin" / "python"
    real = python.read_text(encoding="utf-8").replace(
        'if [[ "$1" == "-c" ]]; then',
        f'if [[ "$1" == "-c" ]]; then PYTHONPATH={falso.parent} exec {sys.executable} "$@"; fi\nif false; then')
    python.write_text(real, encoding="utf-8")
    otro = tmp_path / "otro"
    otro.mkdir()
    env = {**os.environ, "PATH": f"{entorno['bin']}:{os.environ['PATH']}", "DECA_APP_DIR": str(entorno["app"]),
           "DECA_BACKUP_DIR": str(entorno["app"] / "backups"), "FALLA": "nada-falla"}
    r = subprocess.run(["bash", str(entorno["guion"])], env=env, cwd=otro, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    assert "-m deca backup" in entorno["registro"].read_text(encoding="utf-8"), r.stdout


def test_las_ordenes_de_la_app_llevan_la_configuracion_del_servicio(entorno: dict[str, Path]) -> None:
    r, pasos = _desplegar(entorno)
    assert r.returncode == 0, r.stderr
    assert f"DECA_CONFIG={entorno['app']}/data/deca.env" in pasos


def test_avisa_si_el_codigo_no_es_de_root(entorno: dict[str, Path]) -> None:
    """Instalación anterior (código de deca): sigue, pero avisa."""
    r, pasos = _desplegar(entorno, dueno="deca")
    assert r.returncode == 0 and "puede modificar este guion" in r.stderr
    assert any("pull --ff-only" in p for p in pasos)


def test_con_el_codigo_de_root_no_avisa(entorno: dict[str, Path]) -> None:
    r, _ = _desplegar(entorno, dueno="root")
    assert r.returncode == 0 and "puede modificar" not in r.stderr


def test_las_pistas_de_deploy_usan_env_bajo_sudo() -> None:
    """``sudo -u X VAR=valor orden`` lo rechaza la política por defecto de sudo (ce967ee): hace falta ``env``."""
    texto = (Path(__file__).parent.parent / "deploy" / "deploy.sh").read_text(encoding="utf-8")
    malas = [x for x in texto.splitlines() if re.search(r"sudo -u \S+ (?!env )[A-Z_]+=", x)]
    assert not malas, malas

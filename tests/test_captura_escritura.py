"""Una foto cuya escritura se corta (disco lleno) no queda a medias en ``fotos/``: como el fichero se comparte por
hash y solo se escribe si no existe, uno truncado se reutilizaría para siempre en cada subida de la misma foto."""
from __future__ import annotations

import sqlite3

import pytest

from deca.config import Settings
from deca.models import Usuario
from deca.services import captura

resource = pytest.importorskip("resource")
signal = pytest.importorskip("signal")


def test_foto_cortada_al_escribir_no_queda_en_disco(
    conn: sqlite3.Connection, settings: Settings, usuario_conductor: Usuario
) -> None:
    sha = "a" * 64
    foto = captura._Foto(jpeg=b"\xff" * 200_000, sha256=sha, ruta_rel=f"fotos/2026/12/{sha}.jpg")
    destino = settings.data_dir / foto.ruta_rel
    destino.parent.mkdir(parents=True, exist_ok=True)
    limite = resource.getrlimit(resource.RLIMIT_FSIZE)
    senal = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # sin esto el proceso muere en vez de recibir EFBIG
    resource.setrlimit(resource.RLIMIT_FSIZE, (50_000, limite[1]))
    try:
        with pytest.raises(OSError):
            captura._insertar_fotos(conn, settings, usuario_conductor, [foto], [None], None)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limite)
        signal.signal(signal.SIGXFSZ, senal)
    assert not destino.exists()
    assert not list(destino.parent.iterdir())  # ni el temporal

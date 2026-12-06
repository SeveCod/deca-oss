"""auth.py: hash/verify de PIN y sesión firmada (las rutas HTTP las prueba la capa web)."""

from __future__ import annotations

import sqlite3
import time

import pytest
from itsdangerous import TimestampSigner

from deca import auth
from deca.config import CLAVES_DE_EJEMPLO, Settings
from deca.models import Usuario


def test_hash_pin_formato_y_salt_aleatorio() -> None:
    h1, h2 = auth.hash_pin("1234"), auth.hash_pin("1234")
    esquema, salt, digest = h1.split("$")
    assert esquema == "scrypt"
    assert len(bytes.fromhex(salt)) == 16
    assert len(bytes.fromhex(digest)) == 32
    assert h1 != h2  # salt distinto cada vez
    assert "1234" not in (esquema, salt, digest)  # no en claro (en el hex puede salir «1234» por azar)


def test_verify_pin() -> None:
    h = auth.hash_pin("0420")
    assert auth.verify_pin("0420", h)
    assert not auth.verify_pin("0421", h)
    assert not auth.verify_pin("", h)


@pytest.mark.parametrize("malo", ["", "texto", "scrypt$zz$zz", "bcrypt$00$00", "scrypt$00"])
def test_verify_pin_hash_mal_formado(malo: str) -> None:
    assert auth.verify_pin("1234", malo) is False


def test_sesion_ida_y_vuelta(settings: Settings, usuario_conductor: Usuario) -> None:
    token = auth.crear_sesion(usuario_conductor, settings)
    assert auth.leer_sesion(token, settings) == {"uid": usuario_conductor.id, "rol": "conductor", "v": 0}


def test_sesion_manipulada_o_vacia(settings: Settings, usuario_oficina: Usuario) -> None:
    token = auth.crear_sesion(usuario_oficina, settings)
    assert auth.leer_sesion(token[:-2] + ("AA" if token[-2:] != "AA" else "BB"), settings) is None
    assert auth.leer_sesion("", settings) is None
    assert auth.leer_sesion(None, settings) is None
    otra = settings.model_copy(update={"secret_key": "otra-clave-distinta-de-pruebas"})
    assert auth.leer_sesion(token, otra) is None


def test_sesion_caducada(settings: Settings, usuario_oficina: Usuario, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un token firmado hace más de ``sesion_dias`` ya no vale; uno de hace un poco menos, sí."""
    ahora = int(time.time())
    limite = settings.sesion_dias * 86400

    def token_de_hace(segundos: int) -> str:
        with monkeypatch.context() as m:
            m.setattr(TimestampSigner, "get_timestamp", lambda self: ahora - segundos)
            return auth.crear_sesion(usuario_oficina, settings)

    assert auth.leer_sesion(token_de_hace(limite - 60), settings) is not None
    assert auth.leer_sesion(token_de_hace(limite + 60), settings) is None


def test_autenticar(conn: sqlite3.Connection, usuario_oficina: Usuario) -> None:
    assert auth.autenticar(conn, "ANA ", "1234") is not None
    assert auth.autenticar(conn, "ana", "9999") is None
    assert auth.autenticar(conn, "nadie", "1234") is None
    conn.execute("UPDATE usuarios SET activo = 0 WHERE id = ?", (usuario_oficina.id,))
    assert auth.autenticar(conn, "ana", "1234") is None


@pytest.mark.parametrize("base_url", ["https://deca.example.com", "http://127.0.0.1:8010"])
@pytest.mark.parametrize("clave", sorted(CLAVES_DE_EJEMPLO))
def test_con_la_clave_de_ejemplo_se_genera_una_propia_y_se_conserva(
    settings: Settings, clave: str, base_url: str
) -> None:
    """La clave publicada nunca firma sesiones, tampoco con BASE_URL local (Docker escucha en 0.0.0.0)."""
    from deca.web.app import create_app

    s1 = settings.model_copy(update={"secret_key": clave, "base_url": base_url})
    create_app(s1)
    fichero = settings.data_dir / "secret_key"
    assert s1.secret_key not in CLAVES_DE_EJEMPLO and len(s1.secret_key) >= 32
    assert fichero.read_text(encoding="utf-8").strip() == s1.secret_key
    assert fichero.stat().st_mode & 0o777 == 0o600
    s2 = settings.model_copy(update={"secret_key": clave, "base_url": base_url})
    create_app(s2)
    assert s2.secret_key == s1.secret_key  # tras reiniciar, las sesiones siguen valiendo


def test_una_clave_propia_no_se_toca(settings: Settings) -> None:
    from deca.web.app import create_app

    create_app(settings)
    assert settings.secret_key == "clave-de-pruebas-suficientemente-larga"
    assert not (settings.data_dir / "secret_key").exists()


@pytest.mark.parametrize("contenido", ["", "   \n", "corta"])
def test_un_fichero_de_clave_vacio_o_corto_se_regenera(settings: Settings, contenido: str) -> None:
    """Un corte entre crear y escribir el fichero (o un disco lleno) no deja firmar con una clave vacía."""
    from deca.web.app import create_app

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "secret_key").write_text(contenido, encoding="utf-8")
    s = settings.model_copy(update={"secret_key": min(CLAVES_DE_EJEMPLO)})
    create_app(s)
    assert len(s.secret_key) >= 32
    assert (settings.data_dir / "secret_key").read_text(encoding="utf-8").strip() == s.secret_key
    assert (settings.data_dir / "secret_key").stat().st_mode & 0o777 == 0o600

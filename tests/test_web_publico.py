"""Rutas públicas: PDF por URL del QR, QR, healthz y ficheros de la PWA."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest
from conftest_web import client  # noqa: F401  (fixture)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Deca, Usuario
from deca.services import decas


def test_healthz_publico_no_revela_version_ni_configuracion(client: TestClient) -> None:  # noqa: F811
    """Público y sin sesión: solo dice que la app responde. La versión y el estado, con ``python -m deca estado``."""
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_head_en_rutas_publicas_no_da_405(client: TestClient) -> None:  # noqa: F811
    """Monitores y ``curl -sI`` (INSTALL) usan HEAD: tiene que responder como GET, sin cuerpo."""
    assert client.head("/healthz").status_code == 200
    assert client.head("/d/00000000-0000-4000-8000-000000000000.pdf").status_code == 404
    assert client.head("/qr/00000000-0000-4000-8000-000000000000.png").status_code == 404


def test_nombre_de_la_app_y_bot_sin_nombre_salen_de_la_configuracion(
    settings: Settings, usuario_oficina: Usuario,
) -> None:
    """``APP_NOMBRE`` en el título, la cabecera y la API; sin ``TELEGRAM_BOT_USERNAME``, ningún enlace a t.me."""
    from deca.web.app import create_app

    propio = settings.model_copy(update={"app_nombre": "Transportes Ejemplo DeCA", "telegram_bot_username": ""})
    app = create_app(propio)
    assert app.title == "Transportes Ejemplo DeCA"
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        login = c.get("/login").text
        assert "<title>Entrar · Transportes Ejemplo DeCA</title>" in login
        assert '<a class="marca" href="/">Transportes Ejemplo DeCA</a>' in login
        assert c.post("/login", data={"usuario": "ana", "pin": "1234"}).status_code == 303
        telegram = c.get("/mi-telegram").text
        assert "t.me/" not in telegram and "el bot de Telegram de la empresa" in telegram


def test_pdf_publico_sin_cookies(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    r = client.get(f"/d/{d.uuid_url}.pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-robots-tag"] == "noindex, nofollow"  # NIF, direcciones y matrícula: fuera de buscadores
    assert r.content.startswith(b"%PDF")
    assert not client.cookies


def test_pdf_uuid_inexistente(client: TestClient) -> None:  # noqa: F811
    r = client.get("/d/0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d.pdf")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")


def test_pdf_de_version_sustituida_da_410_con_la_version_vigente(
    client: TestClient, tres_versiones: tuple[Deca, Deca, Deca],  # noqa: F811
) -> None:
    v1, v2, v3 = tres_versiones
    for viejo in (v1, v2):
        r = client.get(f"/d/{viejo.uuid_url}.pdf")
        assert r.status_code == 410
        assert r.headers["content-type"].startswith("text/plain")
        assert r.headers["cache-control"] == "no-store"
        assert "sustituido por v3" in r.text and v1.numero in r.text
        assert v3.uuid_url not in r.text  # la URL nueva es un secreto: no se revela desde la vieja
    vigente = client.get(f"/d/{v3.uuid_url}.pdf")
    assert vigente.status_code == 200 and vigente.headers["content-type"] == "application/pdf"


def test_pdf_anulado_sigue_dando_404(
    client: TestClient, conn: sqlite3.Connection, settings: Settings,  # noqa: F811
    usuario_oficina: Usuario, deca_generado: Callable[..., Deca],
) -> None:
    d = deca_generado()
    decas.anular(conn, settings, d.id, "Error", usuario_oficina)
    assert client.get(f"/d/{d.uuid_url}.pdf").status_code == 404


@pytest.mark.parametrize(
    "ruta",
    [
        "/d/%2e%2e%2fdeca.sqlite",
        "/d/..%2F..%2Fdeca.sqlite.pdf",
        "/d/no-es-un-uuid.pdf",
        "/d/0B1C2D3E-4F50-4A6B-8C7D-9E0F1A2B3C4D.pdf",  # mayúsculas: no es el formato que se emite
        "/d/0b1c2d3e-4f50-1a6b-8c7d-9e0f1a2b3c4d.pdf",  # versión 1, no 4
        "/d/0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d.txt",
    ],
)
def test_pdf_ruta_malformada_da_404(client: TestClient, ruta: str) -> None:  # noqa: F811
    assert client.get(ruta).status_code == 404


def test_qr_png(client: TestClient, deca_generado: Callable[..., Deca]) -> None:  # noqa: F811
    d = deca_generado()
    r = client.get(f"/qr/{d.uuid_url}.png")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content.startswith(b"\x89PNG")
    assert "max-age=86400" in r.headers["cache-control"]
    assert client.get("/qr/0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d.png").status_code == 404


def test_service_worker_y_manifest(client: TestClient) -> None:  # noqa: F811
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert r.headers["service-worker-allowed"] == "/"
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200
    assert m.headers["content-type"].startswith("application/manifest+json")
    assert m.json()["start_url"] == "/conductor"


def test_ningun_estatico_cae_en_el_bloqueo_de_nginx_de_lab() -> None:
    """``/etc/nginx/snippets/security-block.conf`` (compartido por todos los vhosts) responde 444 a
    cualquier ruta que contenga estas palabras: jsQR en ``static/vendor/`` dio 520 en Cloudflare."""
    import re

    from deca.web.routes_publico import STATIC_DIR

    bloqueo = re.compile(r"/(vendor|telescope|debug|actuator|solr|console|manager|admin-console|jmx-console)",
                         re.IGNORECASE)
    rutas = [f"/static/{p.relative_to(STATIC_DIR).as_posix()}" for p in STATIC_DIR.rglob("*") if p.is_file()]
    assert rutas and [r for r in rutas if bloqueo.search(r)] == []


def test_si_la_ultima_version_esta_anulada_las_sustituidas_dicen_anulado(
    client: TestClient, conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,  # noqa: F811
    tres_versiones: tuple[Deca, Deca, Deca],
) -> None:
    v1, v2, v3 = tres_versiones
    decas.anular(conn, settings, v3.id, "Viaje cancelado", usuario_oficina)
    for viejo in (v1, v2):
        r = client.get(f"/d/{viejo.uuid_url}.pdf")
        assert r.status_code == 410 and r.headers["content-type"].startswith("text/plain")
        assert r.text.strip() == f"DeCA {v1.numero}: anulado"
    assert client.get(f"/d/{v3.uuid_url}.pdf").status_code == 404  # la anulada misma: retirada, como siempre


def test_healthz_falla_si_la_bd_no_responde(client: TestClient, settings: Settings) -> None:  # noqa: F811
    """Un monitor contra /healthz tiene que enterarse de una BD rota, sin que se le diga el detalle."""
    assert client.get("/healthz").status_code == 200
    settings.db_path.write_bytes(b"esto no es una base de datos SQLite " * 200)
    for f in (settings.db_path.with_name(settings.db_path.name + s) for s in ("-wal", "-shm")):
        f.unlink(missing_ok=True)
    r = client.get("/healthz")
    assert r.status_code == 503 and r.json() == {"ok": False, "motivo": "bd"}


def test_healthz_falla_con_503_si_el_disco_no_deja_abrir_la_bd(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Carpeta de datos sin permisos o que es un fichero (``mkdir`` lanza OSError, no sqlite3.Error)."""
    from deca.web import routes_publico

    def sin_permiso(settings: object) -> None:
        raise PermissionError("sin permiso")

    monkeypatch.setattr(routes_publico.db, "connect", sin_permiso)
    r = client.get("/healthz")
    assert r.status_code == 503 and r.json() == {"ok": False, "motivo": "bd"}

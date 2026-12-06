"""Control de acceso: qué ve y qué puede hacer cada rol (auditorías 2026-10-01 y 2026-10-02).

Cada test nació de un hallazgo reproducido; si alguno se cae, se ha reabierto un agujero.
"""

from __future__ import annotations

import io
import re
import sqlite3

from conftest_web import client, login  # noqa: F401
from fastapi.testclient import TestClient
from PIL import Image

from deca.models import Cargador
from deca.services import fichas


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(buf, format="JPEG")
    return buf.getvalue()


def _id(loc: str) -> int:
    m = re.search(r"/decas/(\d+)", loc)
    assert m, loc
    return int(m.group(1))


def _form(cargador_id: int, foto_id: str = "") -> dict[str, object]:
    return {
        "cargador_id": str(cargador_id), "fecha_transporte": "2026-10-05",
        "matricula_tractora": "1234KLM", "matricula_semirremolque": "", "autorizacion_especial": "",
        "observaciones": "", "envio_origen": ["A"], "envio_destino": ["B"], "envio_naturaleza": ["C"],
        "envio_peso_kg": ["100"], "envio_magnitud_alternativa": [""], "envio_foto_id": [foto_id],
    }


def _borrador_con_foto(client: TestClient, conn: sqlite3.Connection) -> tuple[int, int]:  # noqa: F811
    deca_id = _id(client.post("/decas/nuevo/foto", files={"fotos": ("a.jpg", _jpeg(), "image/jpeg")})
                  .headers["location"])
    foto_id = conn.execute("SELECT id FROM fotos WHERE deca_id = ?", (deca_id,)).fetchone()[0]
    return deca_id, foto_id


def test_no_se_enlaza_la_foto_de_un_albaran_ajeno(
    conn: sqlite3.Connection, client: TestClient, login, cargador: Cargador,  # noqa: F811
) -> None:
    fichas.crear_usuario(conn, nombre="X", usuario="pablo", pin="5678", rol="conductor")
    fichas.crear_usuario(conn, nombre="E", usuario="eva", pin="4321", rol="conductor")
    login("pablo", "5678")
    deca_x, foto_x = _borrador_con_foto(client, conn)
    client.post("/logout")
    client.cookies.clear()

    login("eva", "4321")
    assert client.get(f"/decas/{deca_x}/foto/{foto_x}").status_code == 404
    deca_e = _id(client.post("/decas/nuevo/manual").headers["location"])
    r = client.post(f"/decas/{deca_e}/editar", data=_form(cargador.id, str(foto_x)))
    assert r.status_code == 422 and "no es de este DeCA" in r.text
    assert conn.execute("SELECT COUNT(*) FROM envios WHERE foto_id = ? AND deca_id = ?",
                        (foto_x, deca_e)).fetchone()[0] == 0
    assert client.get(f"/decas/{deca_e}/foto/{foto_x}").status_code == 404


def test_la_foto_propia_se_puede_seguir_enlazando(
    conn: sqlite3.Connection, client: TestClient, login, cargador: Cargador,  # noqa: F811
) -> None:
    fichas.crear_usuario(conn, nombre="X", usuario="pablo", pin="5678", rol="conductor")
    login("pablo", "5678")
    deca_id, foto_id = _borrador_con_foto(client, conn)
    r = client.post(f"/decas/{deca_id}/editar", data=_form(cargador.id, str(foto_id)))
    assert r.status_code == 303
    assert client.get(f"/decas/{deca_id}/foto/{foto_id}").status_code == 200


def _cookie_robada(client: TestClient, login) -> str:  # noqa: F811
    login("pablo", "5678")
    cookie = client.cookies.get("deca_sesion")
    assert cookie
    return cookie


def _con_cookie(client: TestClient, cookie: str) -> TestClient:  # noqa: F811
    client.cookies.clear()
    client.cookies.set("deca_sesion", cookie)
    return client


def test_logout_invalida_una_copia_de_la_cookie(
    client: TestClient, login, usuario_conductor,  # noqa: F811
) -> None:
    robada = _cookie_robada(client, login)
    assert client.get("/conductor").status_code == 200
    client.post("/logout")
    assert _con_cookie(client, robada).get("/conductor").status_code == 303  # a /login


def test_cambiar_el_pin_invalida_las_sesiones_abiertas(
    conn: sqlite3.Connection, client: TestClient, login, usuario_conductor,  # noqa: F811
) -> None:
    robada = _cookie_robada(client, login)
    fichas.cambiar_pin(conn, usuario_conductor.id, "999999")
    assert _con_cookie(client, robada).get("/conductor").status_code == 303
    client.cookies.clear()
    login("pablo", "999999")
    assert client.get("/conductor").status_code == 200


def test_dar_de_baja_invalida_las_sesiones_abiertas(
    conn: sqlite3.Connection, client: TestClient, login, usuario_conductor,  # noqa: F811
) -> None:
    _cookie_robada(client, login)
    fichas.baja_usuario(conn, usuario_conductor.id)
    assert client.get("/conductor").status_code == 303


# ---------------------------------------------------------------- DeCA y terceros ajenos

def _tercero(conn: sqlite3.Connection, conductor_id: int, guardado_por: int, url: str) -> int:
    from deca.tiempo import ahora_iso

    return conn.execute(
        "INSERT INTO decas_terceros (url_origen, sha256, tamano_pdf, validacion_estado, validacion_detalle,"
        " conductor_id, guardado_por, guardado_en, fecha_transporte, cargador)"
        " VALUES (?, ?, 1, 'ok', '[]', ?, ?, ?, date('now'), 'Cargador de ' || ?)",
        (url, url, conductor_id, guardado_por, ahora_iso(), url),
    ).lastrowid or 0


def test_conductor_no_ve_ni_toca_el_deca_de_otro(
    conn: sqlite3.Connection, client: TestClient, login, deca_generado, usuario_conductor,  # noqa: F811
) -> None:
    ajeno = deca_generado()  # asignado al conductor «chofer»
    login("pablo", "5678")
    assert client.get(f"/decas/{ajeno.id}").status_code == 404
    assert client.get(f"/decas/{ajeno.id}/modificar").status_code == 404
    assert client.post(f"/decas/{ajeno.id}/en-ruta").status_code == 404
    assert ajeno.numero not in client.get("/decas").text
    assert ajeno.numero not in client.get("/conductor").text
    assert conn.execute("SELECT estado FROM decas WHERE id = ?", (ajeno.id,)).fetchone()[0] == "generado"


def test_conductor_ve_lo_suyo_y_oficina_todo(
    client: TestClient, login, deca_generado, usuario_oficina, conductor_asignado,  # noqa: F811
) -> None:
    propio = deca_generado()
    login("chofer", "2468")
    assert client.get(f"/decas/{propio.id}").status_code == 200
    assert propio.numero in client.get("/decas").text
    client.cookies.clear()
    login("ana", "1234")
    assert client.get(f"/decas/{propio.id}").status_code == 200


def test_solo_oficina_anula(
    conn: sqlite3.Connection, client: TestClient, login, deca_generado, conductor_asignado,  # noqa: F811
) -> None:
    propio = deca_generado()
    login("chofer", "2468")
    assert client.post(f"/decas/{propio.id}/anular", data={"motivo": "x"}).status_code == 403
    assert conn.execute("SELECT estado FROM decas WHERE id = ?", (propio.id,)).fetchone()[0] == "generado"


def test_conductor_no_ve_el_deca_de_tercero_de_otro(
    conn: sqlite3.Connection, client: TestClient, login, usuario_oficina, usuario_conductor,  # noqa: F811
    conductor_asignado,
) -> None:
    ajeno = _tercero(conn, conductor_asignado.id, usuario_oficina.id, "https://t.test/ajeno.pdf")
    propio = _tercero(conn, usuario_conductor.id, usuario_oficina.id, "https://t.test/propio.pdf")
    login("pablo", "5678")
    for ruta in (f"/terceros/{ajeno}", f"/terceros/{ajeno}/pdf", f"/terceros/{ajeno}/qr.png"):
        assert client.get(ruta).status_code == 404, ruta
    assert client.get(f"/terceros/{propio}").status_code == 200
    for pagina in ("/terceros", "/conductor"):
        html = client.get(pagina).text
        assert "Cargador de https://t.test/propio.pdf" in html, pagina
        assert "Cargador de https://t.test/ajeno.pdf" not in html, pagina


def test_solo_oficina_reasigna_un_deca_de_tercero(
    conn: sqlite3.Connection, client: TestClient, login, usuario_oficina, usuario_conductor,  # noqa: F811
) -> None:
    propio = _tercero(conn, usuario_conductor.id, usuario_conductor.id, "https://t.test/p.pdf")
    login("pablo", "5678")
    r = client.post(f"/terceros/{propio}/conductor", data={"conductor_id": ""})
    assert r.status_code == 403
    assert conn.execute("SELECT conductor_id FROM decas_terceros WHERE id = ?", (propio,)).fetchone()[0] \
        == usuario_conductor.id


def test_nadie_marca_entregado_a_mano(
    conn: sqlite3.Connection, client: TestClient, login, deca_generado, usuario_oficina,  # noqa: F811
) -> None:
    """«Entregado» solo lo pone la tarea diaria (decisión del propietario, 2026-10-04)."""
    d = deca_generado()
    login("ana", "1234")
    html = client.get(f"/decas/{d.id}").text
    assert "/entregado" not in html and "deshacer-entregado" not in html
    for ruta in ("entregado", "deshacer-entregado"):
        assert client.post(f"/decas/{d.id}/{ruta}", data={"motivo": "x"}).status_code in (404, 405)
    assert conn.execute("SELECT estado FROM decas WHERE id = ?", (d.id,)).fetchone()[0] == "generado"

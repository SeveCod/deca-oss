"""HTTP de ``routes_fichas``: bajas, reactivaciones, guardias, PIN, altas y ediciones. Efecto comprobado en BD."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.auth import verify_pin
from deca.models import Cargador, Usuario, Vehiculo
from deca.services import fichas

Login = Callable[[str, str], TestClient]


def _activo(conn: sqlite3.Connection, tabla: str, id_: int) -> int:
    return conn.execute(f"SELECT activo FROM {tabla} WHERE id = ?", (id_,)).fetchone()[0]


@pytest.fixture
def oficina(login: Login, usuario_oficina: Usuario) -> TestClient:  # noqa: F811
    return login("ana", "1234")


# ---------------------------------------------------------------- baja / reactivar (cargador, vehículo, usuario)


@pytest.fixture
def ids(cargador: Cargador, vehiculo: Vehiculo, usuario_conductor: Usuario) -> dict[str, int]:
    return {"cargadores": cargador.id, "vehiculos": vehiculo.id, "usuarios": usuario_conductor.id}


@pytest.mark.parametrize("ficha", ["cargadores", "vehiculos", "usuarios"])
def test_baja_y_reactivar(oficina: TestClient, conn: sqlite3.Connection, ids: dict[str, int], ficha: str) -> None:
    id_ = ids[ficha]
    assert _activo(conn, ficha, id_) == 1
    r = oficina.post(f"/{ficha}/{id_}/baja")
    assert (r.status_code, r.headers["location"]) == (303, f"/{ficha}?msg=baja")
    assert _activo(conn, ficha, id_) == 0
    r = oficina.post(f"/{ficha}/{id_}/reactivar")
    assert (r.status_code, r.headers["location"]) == (303, f"/{ficha}?msg=reactivado")
    assert _activo(conn, ficha, id_) == 1


def test_baja_solo_afecta_a_esa_ficha(
    oficina: TestClient, conn: sqlite3.Connection, vehiculo: Vehiculo
) -> None:
    otro = fichas.crear_vehiculo(conn, matricula="9999 ZZZ", tipo="tractora")
    oficina.post(f"/vehiculos/{vehiculo.id}/baja")
    assert _activo(conn, "vehiculos", vehiculo.id) == 0
    assert _activo(conn, "vehiculos", otro.id) == 1


def test_autobaja_bloqueada(oficina: TestClient, conn: sqlite3.Connection, usuario_oficina: Usuario) -> None:
    r = oficina.post(f"/usuarios/{usuario_oficina.id}/baja")
    assert (r.status_code, r.headers["location"]) == (303, "/usuarios?msg=transicion")
    assert _activo(conn, "usuarios", usuario_oficina.id) == 1
    assert oficina.get("/usuarios").status_code == 200  # la sesión sigue viva


def test_oficina_puede_dar_de_baja_a_otra_oficina(
    oficina: TestClient, conn: sqlite3.Connection
) -> None:
    otra = fichas.crear_usuario(conn, nombre="Beatriz", usuario="bea", pin="4321", rol="oficina")
    oficina.post(f"/usuarios/{otra.id}/baja")
    assert _activo(conn, "usuarios", otra.id) == 0


# ---------------------------------------------------------------- usuarios: alta, edición, rol, PIN


def test_alta_usuario_valida(oficina: TestClient, conn: sqlite3.Connection) -> None:
    r = oficina.post("/usuarios/nuevo", data={"nombre": "Marta", "usuario": "Marta", "rol": "conductor",
                                              "vehiculo_habitual_id": "", "pin": "13579"})
    assert (r.status_code, r.headers["location"]) == (303, "/usuarios?msg=creado")
    u = fichas.obtener_usuario_por_login(conn, "marta")
    assert u is not None and u.rol == "conductor" and u.nombre == "Marta"
    assert verify_pin("13579", u.pin_hash)


@pytest.mark.parametrize("datos, texto", [
    ({"nombre": "M", "usuario": "m1", "rol": "conductor", "pin": "12"}, "PIN"),
    ({"nombre": "M", "usuario": "m1", "rol": "jefe", "pin": "1234"}, "Rol no válido"),
    ({"nombre": "", "usuario": "m1", "rol": "conductor", "pin": "1234"}, "Nombre"),
    ({"nombre": "M", "usuario": "ana", "rol": "conductor", "pin": "1234"}, "Ya existe el usuario ana"),
])
def test_alta_usuario_invalida_422(
    oficina: TestClient, conn: sqlite3.Connection, datos: dict[str, str], texto: str
) -> None:
    antes = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
    r = oficina.post("/usuarios/nuevo", data=datos)
    assert r.status_code == 422
    assert texto in r.text
    assert conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0] == antes


def test_editar_usuario(oficina: TestClient, conn: sqlite3.Connection, usuario_conductor: Usuario,
                        vehiculo: Vehiculo) -> None:
    r = oficina.post(f"/usuarios/{usuario_conductor.id}/editar", data={
        "nombre": "Pablo Nuevo", "usuario": "PABLO2", "rol": "conductor", "vehiculo_habitual_id": str(vehiculo.id)})
    assert (r.status_code, r.headers["location"]) == (303, "/usuarios?msg=actualizado")
    u = fichas.obtener_usuario(conn, usuario_conductor.id)
    assert (u.nombre, u.usuario, u.vehiculo_habitual_id) == ("Pablo Nuevo", "pablo2", vehiculo.id)
    # Vehículo vacío = quitarlo
    oficina.post(f"/usuarios/{usuario_conductor.id}/editar", data={
        "nombre": "Pablo Nuevo", "usuario": "pablo2", "rol": "conductor", "vehiculo_habitual_id": ""})
    assert fichas.obtener_usuario(conn, usuario_conductor.id).vehiculo_habitual_id is None


def test_editar_usuario_duplicado_422(oficina: TestClient, conn: sqlite3.Connection,
                                      usuario_conductor: Usuario) -> None:
    r = oficina.post(f"/usuarios/{usuario_conductor.id}/editar", data={
        "nombre": "X", "usuario": "ana", "rol": "conductor", "vehiculo_habitual_id": ""})
    assert r.status_code == 422 and "Ya existe el usuario ana" in r.text
    assert fichas.obtener_usuario(conn, usuario_conductor.id).usuario == "pablo"


def test_no_puedes_quitarte_el_rol_oficina(
    oficina: TestClient, conn: sqlite3.Connection, usuario_oficina: Usuario
) -> None:
    r = oficina.post(f"/usuarios/{usuario_oficina.id}/editar", data={
        "nombre": "Ana", "usuario": "ana", "rol": "conductor", "vehiculo_habitual_id": ""})
    assert r.status_code == 422
    assert "No puedes quitarte a ti mismo el rol de oficina" in r.text
    assert fichas.obtener_usuario(conn, usuario_oficina.id).rol == "oficina"


def test_puedes_editarte_manteniendo_oficina(
    oficina: TestClient, conn: sqlite3.Connection, usuario_oficina: Usuario
) -> None:
    r = oficina.post(f"/usuarios/{usuario_oficina.id}/editar", data={
        "nombre": "Ana Renombrada", "usuario": "ana", "rol": "oficina", "vehiculo_habitual_id": ""})
    assert r.status_code == 303
    assert fichas.obtener_usuario(conn, usuario_oficina.id).nombre == "Ana Renombrada"


def test_otro_usuario_si_puede_pasar_de_oficina_a_conductor(oficina: TestClient, conn: sqlite3.Connection) -> None:
    otra = fichas.crear_usuario(conn, nombre="Bea", usuario="bea", pin="4321", rol="oficina")
    r = oficina.post(f"/usuarios/{otra.id}/editar", data={
        "nombre": "Bea", "usuario": "bea", "rol": "conductor", "vehiculo_habitual_id": ""})
    assert r.status_code == 303
    assert fichas.obtener_usuario(conn, otra.id).rol == "conductor"


def test_cambio_de_pin(oficina: TestClient, conn: sqlite3.Connection, usuario_conductor: Usuario,
                       login: Login) -> None:  # noqa: F811
    antes = fichas.obtener_usuario(conn, usuario_conductor.id)
    r = oficina.post(f"/usuarios/{usuario_conductor.id}/pin", data={"pin": "97531"})
    assert (r.status_code, r.headers["location"]) == (303, "/usuarios?msg=pin")
    u = fichas.obtener_usuario(conn, usuario_conductor.id)
    assert verify_pin("97531", u.pin_hash) and not verify_pin("5678", u.pin_hash)
    assert u.sesion_version == antes.sesion_version + 1  # sus cookies anteriores dejan de valer


def test_cambio_de_pin_invalido_422(oficina: TestClient, conn: sqlite3.Connection,
                                    usuario_conductor: Usuario) -> None:
    r = oficina.post(f"/usuarios/{usuario_conductor.id}/pin", data={"pin": "abc"})
    assert r.status_code == 422 and "PIN" in r.text
    assert verify_pin("5678", fichas.obtener_usuario(conn, usuario_conductor.id).pin_hash)


# ---------------------------------------------------------------- cargadores: alta y edición


def test_alta_cargador(oficina: TestClient, conn: sqlite3.Connection) -> None:
    r = oficina.post("/cargadores/nuevo", data={"razon_social": "Nueva S.L.", "nif": "b-12345674",
                                                "domicilio": "Calle 1, Vigo", "email": ""})
    assert (r.status_code, r.headers["location"]) == (303, "/cargadores?msg=creado")
    fila = conn.execute("SELECT razon_social, nif, email FROM cargadores WHERE razon_social = 'Nueva S.L.'").fetchone()
    assert tuple(fila) == ("Nueva S.L.", "B12345674", None)


@pytest.mark.parametrize("datos", [
    {"razon_social": "", "nif": "B12345674", "domicilio": "x"},
    {"razon_social": "X", "nif": "", "domicilio": "x"},
    {"razon_social": "X", "nif": "B12345674", "domicilio": ""},
])
def test_alta_cargador_invalida_422(oficina: TestClient, conn: sqlite3.Connection, cargador: Cargador,
                                    datos: dict[str, str]) -> None:
    r = oficina.post("/cargadores/nuevo", data=datos)
    assert r.status_code == 422
    assert conn.execute("SELECT COUNT(*) FROM cargadores").fetchone()[0] == 1


def test_alta_cargador_nif_duplicado_422(oficina: TestClient, cargador: Cargador) -> None:
    r = oficina.post("/cargadores/nuevo", data={"razon_social": "Otra", "nif": cargador.nif, "domicilio": "x"})
    assert r.status_code == 422 and "Ya existe un cargador" in r.text


def test_editar_cargador(oficina: TestClient, conn: sqlite3.Connection, cargador: Cargador) -> None:
    r = oficina.post(f"/cargadores/{cargador.id}/editar", data={
        "razon_social": "Conservas Renombradas", "nif": cargador.nif, "domicilio": "Otra calle 5", "email": ""})
    assert (r.status_code, r.headers["location"]) == (303, "/cargadores?msg=actualizado")
    c = fichas.obtener_cargador(conn, cargador.id)
    assert (c.razon_social, c.domicilio, c.email) == ("Conservas Renombradas", "Otra calle 5", None)


def test_editar_cargador_invalido_422(oficina: TestClient, conn: sqlite3.Connection, cargador: Cargador) -> None:
    r = oficina.post(f"/cargadores/{cargador.id}/editar", data={
        "razon_social": "", "nif": cargador.nif, "domicilio": "x", "email": ""})
    assert r.status_code == 422
    assert fichas.obtener_cargador(conn, cargador.id).razon_social == cargador.razon_social


def test_editar_cargador_inexistente_404(oficina: TestClient) -> None:
    assert oficina.post("/cargadores/999/editar", data={
        "razon_social": "X", "nif": "B12345674", "domicilio": "x"}).status_code == 404


# ---------------------------------------------------------------- conductor: nada de esto


RUTAS_POST = [
    "/cargadores/{c}/baja", "/cargadores/{c}/reactivar", "/vehiculos/{v}/baja", "/vehiculos/{v}/reactivar",
    "/usuarios/{u}/baja", "/usuarios/{u}/reactivar", "/usuarios/{u}/pin", "/usuarios/{u}/editar",
    "/usuarios/nuevo", "/cargadores/nuevo", "/cargadores/{c}/editar",
]


@pytest.mark.parametrize("ruta", RUTAS_POST)
def test_conductor_recibe_403_y_no_cambia_nada(
    login: Login, conn: sqlite3.Connection, usuario_conductor: Usuario, usuario_oficina: Usuario,  # noqa: F811
    cargador: Cargador, vehiculo: Vehiculo, ruta: str,
) -> None:
    c = login("pablo", "5678")
    url = ruta.format(c=cargador.id, v=vehiculo.id, u=usuario_oficina.id)
    r = c.post(url, data={"pin": "99999", "nombre": "Hack", "usuario": "hack", "rol": "oficina",
                          "razon_social": "Hack", "nif": "B99999999", "domicilio": "x"})
    assert r.status_code == 403
    assert _activo(conn, "cargadores", cargador.id) == 1
    assert _activo(conn, "vehiculos", vehiculo.id) == 1
    u = fichas.obtener_usuario(conn, usuario_oficina.id)
    assert u.activo and u.nombre == "Ana Oficina" and verify_pin("1234", u.pin_hash)
    assert fichas.obtener_usuario_por_login(conn, "hack") is None
    assert fichas.obtener_cargador(conn, cargador.id).razon_social != "Hack"


def test_sin_sesion_redirige_a_login(client: TestClient, cargador: Cargador) -> None:  # noqa: F811
    r = client.post(f"/cargadores/{cargador.id}/baja")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")

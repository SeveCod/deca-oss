"""Freno de fuerza bruta en /login: retardo temporal por usuario (y por usuario + IP), no bloqueo permanente."""
from __future__ import annotations

from conftest_web import client  # noqa: F401  (fixture)
from fastapi.testclient import TestClient

from deca.models import Usuario
from deca.web import routes_auth


def _intento(client: TestClient, usuario: str, pin: str) -> int:  # noqa: F811
    return client.post("/login", data={"usuario": usuario, "pin": pin}, follow_redirects=False).status_code


def test_tras_5_fallos_ni_el_pin_bueno_entra_hasta_que_pasa_la_ventana(
    client: TestClient, usuario_oficina: Usuario, usuario_conductor: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    reloj = [1000.0]
    monkeypatch.setattr(routes_auth.time, "monotonic", lambda: reloj[0])
    assert [_intento(client, "ana", "0000") for _ in range(5)] == [401] * 5
    assert _intento(client, "ANA ", "1234") == 429  # mismo usuario (normalizado): frenado aunque el PIN sea bueno
    assert _intento(client, "pablo", "5678") == 303  # otro usuario no se ve afectado
    reloj[0] += routes_auth.VENTANA_LOGIN_S + 1
    assert _intento(client, "ana", "1234") == 303


def test_el_limite_por_usuario_frena_aunque_cambie_la_ip(
    client: TestClient, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    ips = iter(f"203.0.113.{i}" for i in range(1, 200))
    monkeypatch.setattr(routes_auth, "_ip", lambda request: next(ips))
    codigos = [_intento(client, "ana", "0000") for _ in range(routes_auth.MAX_LOGIN_USUARIO)]
    assert set(codigos) == {401}
    assert _intento(client, "ana", "1234") == 429


def test_en_paralelo_no_se_comprueban_mas_pin_que_el_limite(
    client: TestClient, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    """El intento se reserva antes de verificar el PIN: con peticiones simultáneas, como mucho el límite."""
    import threading
    import time as reloj_real

    from deca import auth

    comprobados: list[str] = []
    candado = threading.Lock()

    def lento(conn, usuario, pin):
        with candado:
            comprobados.append(pin)
        reloj_real.sleep(0.2)  # scrypt real tarda; aquí se exagera para abrir la ventana de la carrera
        return None

    monkeypatch.setattr(auth, "autenticar", lento)
    hilos = [threading.Thread(target=_intento, args=(client, "ana", f"{i:04d}")) for i in range(12)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert len(comprobados) <= routes_auth.MAX_LOGIN_USUARIO_IP


def test_un_login_bueno_no_gasta_plaza(client: TestClient, usuario_oficina: Usuario) -> None:  # noqa: F811
    assert [_intento(client, "ana", "0000") for _ in range(routes_auth.MAX_LOGIN_USUARIO_IP - 1)] == [401] * 4
    assert _intento(client, "ana", "1234") == 303
    client.cookies.clear()
    assert _intento(client, "ana", "0000") == 401  # el 5.º fallo aún se comprueba: el acierto no contó


def test_frenado_por_usuario_no_gasta_la_plaza_de_la_ip(
    client: TestClient, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    reloj = [1000.0]
    ip = ["0"]
    monkeypatch.setattr(routes_auth.time, "monotonic", lambda: reloj[0])
    monkeypatch.setattr(routes_auth, "_ip", lambda request: ip[0])
    for i in range(routes_auth.MAX_LOGIN_USUARIO):  # agota el límite por usuario desde IP distintas
        ip[0] = f"203.0.113.{i}"
        assert _intento(client, "ana", "0000") == 401
    ip[0] = "198.51.100.9"
    reloj[0] += 60
    assert [_intento(client, "ana", "0000") for _ in range(6)] == [429] * 6  # frenados: no cuentan para esta IP
    reloj[0] += routes_auth.VENTANA_LOGIN_S - 30  # caducan los del usuario, no los (no) anotados de esta IP
    assert _intento(client, "ana", "1234") == 303


# ---------------------------------------------------------------- dispositivo conocido y aviso a oficina


def _ataque_desde_ips_distintas(client: TestClient, usuario: str, monkeypatch) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    """Agota el freno por usuario con PIN malos desde IP siempre nuevas (sin cookie de dispositivo)."""
    ips = iter(f"203.0.113.{i}" for i in range(1, 250))
    monkeypatch.setattr(routes_auth, "_ip", lambda request: next(ips))
    guardadas = dict(client.cookies)
    client.cookies.clear()
    assert {_intento(client, usuario, "0000") for _ in range(routes_auth.MAX_LOGIN_USUARIO)} == {401}
    assert _intento(client, usuario, "0000") == 429
    client.cookies.update(guardadas)
    monkeypatch.setattr(routes_auth, "_ip", lambda request: "198.51.100.7")


def test_quien_ya_entro_desde_su_movil_sigue_entrando_aunque_ataquen_su_usuario(
    client: TestClient, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    assert _intento(client, "ana", "1234") == 303  # deja la cookie de dispositivo
    client.post("/logout")
    _ataque_desde_ips_distintas(client, "ana", monkeypatch)
    assert _intento(client, "ana", "1234") == 303


def test_sin_cookie_de_dispositivo_el_freno_por_usuario_sigue(
    client: TestClient, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    _ataque_desde_ips_distintas(client, "ana", monkeypatch)
    client.cookies.clear()
    assert _intento(client, "ana", "1234") == 429


def test_la_cookie_de_otro_usuario_o_manipulada_no_exime(
    client: TestClient, usuario_oficina: Usuario, usuario_conductor: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    assert _intento(client, "pablo", "5678") == 303  # cookie de dispositivo de pablo, no de ana
    client.post("/logout")
    _ataque_desde_ips_distintas(client, "ana", monkeypatch)
    assert _intento(client, "ana", "1234") == 429
    client.cookies.set(routes_auth.COOKIE_DISPOSITIVO, "inventada.firma", path="/login")
    assert _intento(client, "ana", "1234") == 429


def test_el_freno_por_usuario_avisa_a_oficina_una_vez(
    client: TestClient, conn, settings, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    from deca.services import vigilancia

    _ataque_desde_ips_distintas(client, "ana", monkeypatch)
    _intento(client, "ana", "0000")
    filas = conn.execute("SELECT * FROM auditoria WHERE accion = 'login_frenado'").fetchall()
    assert len(filas) == 1  # una por usuario y ventana, por muchos intentos frenados que haya
    mensaje = vigilancia.login_frenado(conn, vigilancia.ahora_utc())
    assert mensaje is not None and "ana" in mensaje


def test_usuario_inexistente_no_llena_la_auditoria(
    client: TestClient, conn, usuario_oficina: Usuario, monkeypatch  # noqa: F811
) -> None:  # type: ignore[no-untyped-def]
    _ataque_desde_ips_distintas(client, "nadie-con-este-nombre", monkeypatch)
    assert conn.execute("SELECT COUNT(*) FROM auditoria WHERE accion = 'login_frenado'").fetchone()[0] == 0

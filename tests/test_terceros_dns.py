"""DNS rebinding: la conexión va a las IP que validó ``comprobar_url``, no a lo que resuelva el DNS después.

respx no abre sockets: aquí se prueba el backend de red con conexiones TCP reales a un servidor local."""
from __future__ import annotations

import socket
import threading
from collections.abc import Iterator

import httpcore
import pytest

from deca.services import terceros


@pytest.fixture
def servidor() -> Iterator[int]:
    """Servidor TCP en 127.0.0.1 que acepta y cierra; devuelve el puerto."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen()
    parar = threading.Event()

    def aceptar() -> None:
        s.settimeout(0.2)
        while not parar.is_set():
            try:
                c, _ = s.accept()
                c.close()
            except OSError:
                continue

    hilo = threading.Thread(target=aceptar, daemon=True)
    hilo.start()
    yield s.getsockname()[1]
    parar.set()
    hilo.join()
    s.close()


def test_conecta_a_la_ip_fijada_y_no_resuelve_el_nombre(servidor: int) -> None:
    backend = terceros._BackendFijado()
    backend.fijar("pdf.ejemplo.invalid", ["127.0.0.1"])  # .invalid no resuelve: si se resolviera, fallaría
    backend.connect_tcp("pdf.ejemplo.invalid", servidor, timeout=2).close()


def test_sin_ip_fijada_no_conecta(servidor: int) -> None:
    with pytest.raises(httpcore.ConnectError):
        terceros._BackendFijado().connect_tcp("localhost", servidor, timeout=2)


def test_si_la_primera_ip_falla_prueba_la_siguiente(servidor: int) -> None:
    backend = terceros._BackendFijado()
    backend.fijar("pdf.ejemplo.invalid", ["::1", "127.0.0.1"])  # el servidor solo escucha en IPv4
    backend.connect_tcp("pdf.ejemplo.invalid", servidor, timeout=2).close()


def test_mayusculas_e_idn_usan_la_misma_clave() -> None:
    assert terceros._clave_host("https://PDF.Ejemplo.com/x.pdf") == "pdf.ejemplo.com"
    assert terceros._clave_host("https://transportes-ñ.es/x.pdf") == "xn--transportes--lhb.es"
    assert terceros._clave_host("https://[2001:db8::1]:8443/x") == "2001:db8::1"


def test_comprobar_url_devuelve_las_ip_validadas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terceros, "_direcciones", lambda host: ["93.184.216.34"])
    assert terceros.comprobar_url("https://pdf.ejemplo.com/x.pdf") == ["93.184.216.34"]


def test_la_descarga_usa_el_backend_fijado() -> None:
    cliente, backend = terceros._cliente()
    with cliente:
        pool = cliente._transport._pool  # type: ignore[attr-defined]
        assert pool._network_backend is backend and isinstance(backend, terceros._BackendFijado)


def test_descargar_pdf_conecta_a_la_ip_validada_y_no_al_nombre(monkeypatch: pytest.MonkeyPatch, settings) -> None:
    """De punta a punta, sin respx: la conexión va a la IP que validó ``comprobar_url``. Si el DNS cambiara
    después (rebinding), el nombre no se vuelve a resolver."""
    destinos: list[str] = []

    def conectar(self, host, port, timeout=None, local_address=None, socket_options=None):
        destinos.append(host)
        raise httpcore.ConnectError("sin red en los tests")

    monkeypatch.setattr(terceros, "_direcciones", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", conectar)
    with pytest.raises(terceros.DescargaFallida):
        terceros.descargar_pdf("https://pdf.ejemplo.com/x.pdf", settings)
    assert destinos == ["93.184.216.34"]

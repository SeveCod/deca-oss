"""Fixtures de dominio: settings con data_dir temporal, BD migrada, usuarios y fichas de ejemplo.

Las fixtures de la capa web (TestClient, login) viven en un fichero aparte del agente web.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from deca.config import Settings
from deca.db import connect, migrate
from deca.models import Cargador, Deca, DecaForm, EnvioForm, Usuario, Vehiculo
from deca.services import decas, fichas
from deca.tiempo import a_madrid

NIF_TRANSPORTISTA = "B27000000"
DOMICILIO_TRANSPORTISTA = "Calle Ejemplo 1, 36000 Vigo (Pontevedra)"
# ``ALBARAN_DECA_PAPEL_REGEX`` de los tests de esa regla: un cargador ficticio que emite su propio DeCA, con tres
# series de albarán (GPX, GPY, GPZ) y un segundo QR, un XML ``<alb alb="GPX/…">`` con el nº del albarán
# Clave falsa de OpenRouter: la red la intercepta respx en los tests que leen fotos
OPENROUTER_FALSO = {"openrouter_api_key": "sk-or-prueba", "openrouter_base_url": "https://openrouter.test/api/v1"}


def sobre_openrouter(contenido: dict[str, Any]) -> dict[str, Any]:
    """Respuesta de chat completions de OpenRouter con ``contenido`` como JSON del mensaje."""
    return {"choices": [{"message": {"content": json.dumps(contenido)}}], "usage": {"total_tokens": 900}}


def jpeg() -> bytes:
    """Foto de albarán mínima (gris liso 800×600) para las subidas de los tests."""
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(buf, format="JPEG")
    return buf.getvalue()


REGEX_DECA_PAPEL = r"^\s*GP[XYZ]\s*/\s*\d|<alb\s+alb="


def sin_v6(sql: str) -> str:
    """``schema.sql`` sin la columna de la v6, para construir BD de versiones anteriores."""
    v6 = ",\n  -- v6: sube al cerrar sesión o cambiar el PIN; invalida las cookies firmadas con la anterior\n" \
         "  sesion_version INTEGER NOT NULL DEFAULT 0);"
    assert v6 in sql
    return sql.replace(v6, ");")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "deca_papel: enciende ALBARAN_DECA_PAPEL_REGEX con REGEX_DECA_PAPEL")


@pytest.fixture(autouse=True)
def _entorno_hermetico(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ningún ajuste llega del entorno del desarrollador: con ``OPENROUTER_API_KEY``, ``TELEGRAM_*`` o
    ``DECA_EXPORT_TOKEN`` definidos, los tests llamarían a la red o cambiarían de comportamiento."""
    nombres = {n.upper() for n in Settings.model_fields}
    for var in list(os.environ):
        if var.upper() in nombres | {"DECA_CONFIG", "DECA_PIN_OFICINA"}:
            monkeypatch.delenv(var)


@pytest.fixture(autouse=True)
def _limite_start_limpio() -> Iterator[None]:
    """El contador de ``/start`` fallidos es del proceso: cada test empieza de cero."""
    from deca.services import telegram
    from deca.web import routes_auth

    telegram.reiniciar_limite_start()
    routes_auth.reiniciar_limite_login()
    yield
    telegram.reiniciar_limite_start()
    routes_auth.reiniciar_limite_login()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Ajustes aislados: no leen el .env del repo y escriben en un directorio temporal."""
    s = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        base_url="https://deca.test",
        secret_key="clave-de-pruebas-suficientemente-larga",
        empresa_razon_social="Transportes Ejemplo S.L.",
        empresa_nif=NIF_TRANSPORTISTA,
        empresa_domicilio=DOMICILIO_TRANSPORTISTA,
        telegram_oficina_espera_min=0,  # la espera de oficina se prueba aparte (test_terceros)
        app_healthz_url="",  # vigilar no consulta la app: sin red (test_alertas_copias lo prueba aparte)
    )
    s.preparar_directorios()
    return s


@pytest.fixture
def conn(settings: Settings) -> Iterator[sqlite3.Connection]:
    c = connect(settings)
    migrate(c)
    yield c
    c.close()


@pytest.fixture
def usuario_oficina(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Ana Oficina", usuario="ana", pin="1234", rol="oficina")


@pytest.fixture
def usuario_conductor(conn: sqlite3.Connection) -> Usuario:
    return fichas.crear_usuario(conn, nombre="Pablo Conductor", usuario="pablo", pin="5678", rol="conductor")


@pytest.fixture
def cargador(conn: sqlite3.Connection) -> Cargador:
    return fichas.crear_cargador(
        conn, razon_social="Conservas Ejemplo S.A.", nif="A00000018",
        domicilio="Avenida de Beiramar 20, 36202 Vigo", email="trafico@conservas.test",
    )


@pytest.fixture
def vehiculo(conn: sqlite3.Connection) -> Vehiculo:
    return fichas.crear_vehiculo(conn, matricula="1234 KLM", tipo="tractora")


@pytest.fixture
def conductor_asignado(conn: sqlite3.Connection) -> Usuario:
    """Conductor por defecto de ``hacer_form``: sin conductor no se puede generar."""
    return fichas.crear_usuario(conn, nombre="Chofer Fixture", usuario="chofer", pin="2468", rol="conductor")


@pytest.fixture
def hacer_form(cargador: Cargador, vehiculo: Vehiculo, conductor_asignado: Usuario) -> Callable[..., DecaForm]:
    """Construye un ``DecaForm`` válido; los kwargs sobrescriben campos."""

    def _hacer(**cambios: Any) -> DecaForm:
        datos: dict[str, Any] = {
            "conductor_id": conductor_asignado.id,
            "cargador_id": cargador.id,
            "fecha_transporte": date(2026, 10, 5),
            "matricula_tractora": vehiculo.matricula,
            "matricula_semirremolque": "R-9876-BCD",
            "observaciones": None,
            "envios": [
                EnvioForm(origen="Puerto de Vigo, muelle de Guixar", destino="Polígono de A Granxa, O Porriño",
                          naturaleza="Contenedor de pescado congelado", peso_kg=24500),
            ],
        }
        datos.update(cambios)
        return DecaForm(**datos)

    return _hacer


@pytest.fixture
def deca_generado(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm]
) -> Callable[..., Deca]:
    """Crea un borrador con ``hacer_form(**cambios)`` y lo genera; devuelve el ``Deca`` generado."""

    def _crear(usuario: Usuario | None = None, **cambios: Any) -> Deca:
        u = usuario or usuario_oficina
        borrador = decas.crear_borrador(conn, hacer_form(**cambios), u, settings)
        return decas.generar(conn, settings, borrador.id, u)

    return _crear


@pytest.fixture
def tres_versiones(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> tuple[Deca, Deca, Deca]:
    """Un DeCA generado y modificado dos veces: (v1 sustituida, v2 sustituida, v3 vigente)."""
    v1 = deca_generado()
    v2 = decas.modificar(conn, settings, v1.id, hacer_form(), "Cambio de destino", usuario_oficina)
    v3 = decas.modificar(conn, settings, v2.id, hacer_form(), "Otro cambio", usuario_oficina)
    return v1, v2, v3


@pytest.fixture
def entregar(conn: sqlite3.Connection, settings: Settings) -> Callable[[int], Deca]:
    """Da por entregado un DeCA por la vía real: la entrega automática a los N días de su creación o transporte."""

    def _entregar(deca_id: int) -> Deca:
        d = decas.obtener(conn, deca_id)[0]
        fecha = max(d.fecha_transporte, a_madrid(d.creado_en, settings.zona_horaria).date())
        ahora = datetime.combine(fecha, time(12), UTC) + timedelta(days=settings.dias_entrega_automatica)
        decas.entregar_vencidos(conn, settings, ahora)
        return decas.obtener(conn, deca_id)[0]

    return _entregar

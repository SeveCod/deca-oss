"""Un DeCA por viaje (carga fraccionada, criterio del asesor 2026-10-05): cada foto es un albarán y da un
movimiento propio (origen, destino, naturaleza, peso y nº de albarán) dentro del mismo DeCA, hasta 5."""

from __future__ import annotations

import base64
import io
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from deca.config import Settings
from deca.db import SCHEMA_PATH, VERSION_ESQUEMA, connect, migrate
from deca.extraccion import ExtraccionResult
from deca.models import Cargador, Usuario
from deca.services import captura, decas, fichas
from deca.web.routes_decas import hoy_madrid

URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"

# Tres albaranes de ejemplo, uno por color de foto
ALBARANES: dict[int, dict[str, str]] = {
    10: {"origen": "Muelle de San Diego, A Coruña", "naturaleza": "Harina de soja", "peso_kg": "30100",
         "numero_albaran": "ABC-00012345", "hora_carga": "13:37:10"},  # con segundos: se guarda como HH:MM
    120: {"origen": "Polígono Industrial Norte", "naturaleza": "Salvado de trigo", "peso_kg": "25040",
          "numero_albaran": "26A000123"},
    240: {"origen": "Punta Ejemplo, Costanova", "naturaleza": "Centeno", "peso_kg": "30020",
          "numero_albaran": "ALB-100200"},
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={
        "openrouter_api_key": "sk-or-prueba", "openrouter_base_url": "https://openrouter.test/api/v1",
    })


def _jpeg(gris: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (gris, gris, gris)).save(buf, format="JPEG")
    return buf.getvalue()


def _responder(request: httpx.Request) -> httpx.Response:
    """Las fotos se leen en paralelo: la respuesta se elige por el color de la imagen, no por orden."""
    url = json.loads(request.content)["messages"][1]["content"][1]["image_url"]["url"]
    gris = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).getpixel((0, 0))[0]
    datos = ALBARANES[min(ALBARANES, key=lambda g: abs(g - gris))]
    campos: dict[str, Any] = {c: {"valor": v, "confianza": "alta"} for c, v in datos.items()}
    campos |= {"destino": {"valor": "PIENOR, Fontelo", "confianza": "media"},
               "cargador_texto": {"valor": "PIENSOS DEL NORTE", "confianza": "baja"},
               "fecha": {"valor": None, "confianza": "baja"}, "notas": None}
    if datos["numero_albaran"] == "26A000123":
        campos["naturaleza"]["confianza"] = "baja"
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(campos)}}]})


def _texto_pdf(ruta: Path) -> str:
    """Texto del PDF con los saltos de línea de las celdas convertidos en espacios."""
    return " ".join("".join(p.extract_text() for p in PdfReader(ruta).pages).split())


_MARCA_DE_TIEMPO = re.compile(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2} \(\d{2}:\d{2} UTC\)")


def _sin_marcas_de_tiempo(texto: str) -> str:
    """Sin «Creado/Última modificación» (reloj real): a las 13:37 de Madrid casarían con la hora de carga."""
    return _MARCA_DE_TIEMPO.sub("", texto)


# ---------------------------------------------------------------- web: foto → borrador → PDF


def test_tres_albaranes_un_deca_con_tres_movimientos(
    login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_oficina: Usuario, usuario_conductor: Usuario, cargador: Cargador,
    conn: sqlite3.Connection,
) -> None:
    c = login("ana", "1234")
    with respx.mock(assert_all_called=True) as mock:
        ruta = mock.post(URL_OPENROUTER).mock(side_effect=_responder)
        r = c.post("/decas/nuevo/foto", files=[("fotos", (f"a{g}.jpg", _jpeg(g), "image/jpeg")) for g in ALBARANES])
    assert ruta.call_count == 3 and r.status_code == 303
    deca_id = int(re.search(r"/decas/(\d+)/editar", r.headers["location"]).group(1))  # type: ignore[union-attr]

    _, envios, _ = decas.obtener(conn, deca_id)
    assert [(e.origen, e.naturaleza, e.peso_kg, e.numero_albaran) for e in envios] == [
        (a["origen"], a["naturaleza"], float(a["peso_kg"]), a["numero_albaran"]) for a in ALBARANES.values()
    ]
    assert len({e.foto_id for e in envios}) == 3  # cada línea, su foto
    assert [e.hora_carga for e in envios] == ["13:37", None, None]  # hora de carga de cada albarán, como HH:MM

    # El formulario pinta la confianza de cada línea con la lectura de su propia foto
    html = c.get(f"/decas/{deca_id}/editar").text
    naturalezas = re.findall(r'<input name="envio_naturaleza" value="([^"]*)"[^>]*?(?:data-confianza="(\w+)")?>', html)
    assert naturalezas == [("Harina de soja", "alta"), ("Salvado de trigo", "baja"), ("Centeno", "alta")]
    assert 'name="envio_numero_albaran" value="ALB-100200"' in html
    assert 'type="time" name="envio_hora_carga" value="13:37"' in html

    hoy = hoy_madrid(settings).isoformat()
    datos: dict[str, Any] = {
        "cargador_id": str(cargador.id), "fecha_transporte": hoy, "matricula_tractora": "4521BBB",
        "matricula_semirremolque": "R7354FFF", "observaciones": "", "conductor_id": str(usuario_conductor.id),
        **{f"envio_{campo}": [getattr(e, campo) if getattr(e, campo) is not None else "" for e in envios]
           for campo in ("origen", "destino", "naturaleza", "magnitud_alternativa", "numero_albaran", "hora_carga")},
        "envio_peso_kg": [f"{e.peso_kg:g}" for e in envios],
        "envio_foto_id": [str(e.foto_id) for e in envios],
    }
    r = c.post(f"/decas/{deca_id}/generar", data=datos)
    assert r.status_code == 303 and "/generar" not in r.headers["location"], re.findall(r"<li>(.*?)</li>", r.text)
    deca, envios, _ = decas.obtener(conn, deca_id)
    assert deca.estado == "generado" and len(envios) == 3

    texto = _texto_pdf(settings.data_dir / (deca.ruta_pdf or ""))
    for a in ALBARANES.values():
        assert a["numero_albaran"] in texto and a["origen"] in texto and a["naturaleza"] in texto
    assert "Albarán" in texto
    assert "13:37" not in _sin_marcas_de_tiempo(texto)  # la hora de carga es un dato interno: jamás sale en el PDF
    assert [e.hora_carga for e in envios] == ["13:37", None, None]
    assert "carga 13:37" in c.get(f"/decas/{deca_id}").text


def test_mas_de_cinco_fotos_no_se_leen(
    login: Callable[[str, str], TestClient], usuario_oficina: Usuario, cargador: Cargador,  # noqa: F811
    conn: sqlite3.Connection,
) -> None:
    c = login("ana", "1234")
    with respx.mock(assert_all_called=False) as mock:
        ruta = mock.post(URL_OPENROUTER).mock(side_effect=_responder)
        r = c.post("/decas/nuevo/foto", files=[("fotos", (f"a{i}.jpg", _jpeg(i * 40), "image/jpeg")) for i in range(6)])
    assert r.status_code == 303 and "sin_fotos" in r.headers["location"]
    assert ruta.call_count == 0 and decas.buscar(conn) == []
    assert "hasta 5" in c.get("/decas/nuevo").text


def test_cinco_fotos_cinco_movimientos(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    sin_clave = settings.model_copy(update={"openrouter_api_key": None})
    res = captura.crear_borrador_desde_fotos(conn, sin_clave, usuario_oficina, [_jpeg(i * 50) for i in range(5)])
    _, envios, _ = decas.obtener(conn, res.borrador.id)
    assert len(envios) == 5 and [e.foto_id for e in envios] == res.fotos
    with pytest.raises(captura.DemasiadosAlbaranes):
        captura.crear_borrador_desde_fotos(conn, sin_clave, usuario_oficina, [_jpeg(i * 40) for i in range(6)])


def test_quitar_la_linea_de_un_albaran_deja_hueco_para_otro(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    sin_clave = settings.model_copy(update={"openrouter_api_key": None})
    res = captura.crear_borrador_desde_fotos(conn, sin_clave, usuario_oficina, [_jpeg(i * 40) for i in range(5)])
    with pytest.raises(captura.DemasiadosAlbaranes):
        captura.adjuntar_foto_a_borrador(conn, sin_clave, usuario_oficina, res.borrador.id, _jpeg(230))
    # Una persona quita la línea de un albarán mal fotografiado: ya cabe otro
    deca, envios, _ = decas.obtener(conn, res.borrador.id)
    form = captura.DecaForm(cargador_id=deca.cargador_id, fecha_transporte=deca.fecha_transporte,
                            matricula_tractora="4521BBB", envios=[
                                captura.EnvioForm(foto_id=e.foto_id) for e in envios[:4]])
    decas.actualizar_borrador(conn, res.borrador.id, form, usuario_oficina)
    captura.adjuntar_foto_a_borrador(conn, sin_clave, usuario_oficina, res.borrador.id, _jpeg(230))
    assert len(decas.obtener(conn, res.borrador.id)[1]) == 5


def test_regla_de_destino_del_vehiculo_en_cada_movimiento(
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador,
) -> None:
    veh = fichas.crear_vehiculo(conn, matricula="4521BBB", tipo="tractora", cargador_defecto_id=cargador.id,
                                destino_defecto="PIENOR, Outeiro s/n, Fontelo")
    marcos = fichas.crear_usuario(conn, nombre="Marcos", usuario="marcos", pin="4444", rol="conductor",
                               vehiculo_habitual_id=veh.id)
    sin_clave = settings.model_copy(update={"openrouter_api_key": None})
    res = captura.crear_borrador_desde_fotos(conn, sin_clave, marcos, [_jpeg(10), _jpeg(200)])
    _, envios, _ = decas.obtener(conn, res.borrador.id)
    assert [e.destino for e in envios] == ["PIENOR, Outeiro s/n, Fontelo"] * 2


def test_regla_de_destino_no_pisa_el_destino_leido_al_crear_ni_al_adjuntar(
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador,
) -> None:
    veh = fichas.crear_vehiculo(conn, matricula="4521BBB", tipo="tractora", destino_defecto="Destino de la regla")
    marcos = fichas.crear_usuario(conn, nombre="Marcos", usuario="marcos", pin="4444", rol="conductor",
                               vehiculo_habitual_id=veh.id)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(side_effect=_responder)
        res = captura.crear_borrador_desde_fotos(conn, settings, marcos, [_jpeg(10)])
        res2 = captura.adjuntar_foto_a_borrador(conn, settings, marcos, res.borrador.id, _jpeg(240))
    _, envios, _ = decas.obtener(conn, res.borrador.id)
    assert [e.destino for e in envios] == ["PIENOR, Fontelo"] * 2  # el leído en cada albarán
    assert not res.destino_regla and not res2.destino_regla


def test_destino_leido_igual_al_de_la_regla_no_se_anuncia_como_regla(
    conn: sqlite3.Connection, settings: Settings, cargador: Cargador,
) -> None:
    veh = fichas.crear_vehiculo(conn, matricula="4521BBB", tipo="tractora", destino_defecto="PIENOR, Fontelo")
    marcos = fichas.crear_usuario(conn, nombre="Marcos", usuario="marcos", pin="4444", rol="conductor",
                               vehiculo_habitual_id=veh.id)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(side_effect=_responder)  # lee «PIENOR, Fontelo», igual que la regla
        res = captura.crear_borrador_desde_fotos(conn, settings, marcos, [_jpeg(10)])
        res2 = captura.adjuntar_foto_a_borrador(conn, settings, marcos, res.borrador.id, _jpeg(240))
    assert not res.destino_regla and not res2.destino_regla


def test_la_misma_foto_dos_veces_es_un_solo_movimiento(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    with respx.mock(assert_all_called=True) as mock:
        ruta = mock.post(URL_OPENROUTER).mock(side_effect=_responder)
        res = captura.crear_borrador_desde_fotos(conn, settings, usuario_oficina, [_jpeg(10), _jpeg(10)])
        assert ruta.call_count == 1
        with pytest.raises(captura.FotoRepetida):  # p. ej. Telegram reenvía el update tras un reinicio
            captura.adjuntar_foto_a_borrador(conn, settings, usuario_oficina, res.borrador.id, _jpeg(10))
        assert ruta.call_count == 1  # la repetida no se lee
    _, envios, _ = decas.obtener(conn, res.borrador.id)
    assert len(envios) == 1 and res.fotos == [envios[0].foto_id]
    assert "Imagen 2 repetida: no se añade otra vez" in res.avisos


def _datos_formulario(html: str, settings: Settings, cargador: Cargador) -> dict[str, Any]:
    """POST tal cual lo enviaría el formulario pintado en ``html`` (con sus líneas y campos ocultos)."""
    def valores(nombre: str) -> list[str]:
        return re.findall(rf'<input[^>]*name="{nombre}"[^>]*value="([^"]*)"', html)
    datos: dict[str, Any] = {f"envio_{c}": valores(f"envio_{c}") for c in
                             ("origen", "destino", "naturaleza", "peso_kg", "magnitud_alternativa", "foto_id",
                              "numero_albaran")}
    return datos | {"cargador_id": str(cargador.id), "fecha_transporte": hoy_madrid(settings).isoformat(),
                    "matricula_tractora": "4521BBB", "matricula_semirremolque": "R7354FFF",
                    "observaciones": "", "ultima_foto": valores("ultima_foto")[0]}


@pytest.mark.parametrize("accion", ["editar", "generar"])
def test_formulario_desfasado_no_pierde_los_albaranes_que_llegan_mientras_se_edita(
    accion: str, login: Callable[[str, str], TestClient],  # noqa: F811
    settings: Settings, usuario_oficina: Usuario, cargador: Cargador, conn: sqlite3.Connection,
) -> None:
    # Álbum en curso: la persona abre el borrador con el primer albarán y, mientras edita, el bot añade el
    # segundo. Guardar o generar con ese formulario no puede borrar el segundo ni generar sin revisarlo.
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(side_effect=_responder)
        res = captura.crear_borrador_desde_fotos(conn, settings, usuario_oficina, [_jpeg(10)])
        c = login("ana", "1234")
        html = c.get(f"/decas/{res.borrador.id}/editar").text
        captura.adjuntar_foto_a_borrador(conn, settings, usuario_oficina, res.borrador.id, _jpeg(240))

    r = c.post(f"/decas/{res.borrador.id}/{accion}", data=_datos_formulario(html, settings, cargador))
    assert r.status_code == 303 and r.headers["location"] == f"/decas/{res.borrador.id}/editar?msg=albaranes_nuevos"
    deca, envios, _ = decas.obtener(conn, res.borrador.id)
    assert deca.estado == "borrador"
    assert [e.numero_albaran for e in envios] == ["ABC-00012345", "ALB-100200"]
    assert "mientras editabas" in c.get(r.headers["location"]).text

    # Con el formulario ya al día, quitar a propósito una línea que la persona veía sí se respeta
    html = c.get(f"/decas/{res.borrador.id}/editar").text
    datos = _datos_formulario(html, settings, cargador)
    datos = {k: (v[:1] if k.startswith("envio_") else v) for k, v in datos.items()}
    r = c.post(f"/decas/{res.borrador.id}/editar", data=datos)
    assert r.headers["location"].endswith("msg=guardado")
    assert [e.numero_albaran for e in decas.obtener(conn, res.borrador.id)[1]] == ["ABC-00012345"]


# ---------------------------------------------------------------- extracción y esquema


def test_lectura_guardada_antes_de_v9_sigue_valiendo() -> None:
    vieja = ExtraccionResult.vacio().model_dump()
    del vieja["numero_albaran"]
    leida = ExtraccionResult.model_validate_json(json.dumps(vieja))
    assert leida.numero_albaran.valor is None and leida.numero_albaran.confianza == "baja"


def test_migracion_v8_a_v9_anade_numero_albaran(tmp_path: Path) -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    v9 = (",\n  -- v9: nº del albarán de este movimiento (un albarán = una línea; carga fraccionada = un DeCA "
          "por viaje)\n  numero_albaran TEXT,\n  -- v10: hora de carga (HH:MM) de este movimiento; dato interno, "
          "NO sale en el PDF\n  hora_carga TEXT);")
    assert v9 in sql
    s = Settings(_env_file=None, data_dir=tmp_path / "v8", secret_key="clave-de-pruebas-suficientemente-larga")
    c = connect(s)
    c.executescript(f"BEGIN;\n{sql.replace(v9, ');')}\nPRAGMA user_version = 8;\nCOMMIT;")
    assert "numero_albaran" not in {r[1] for r in c.execute("PRAGMA table_info(envios)")}
    migrate(c)
    assert c.execute("PRAGMA user_version").fetchone()[0] == VERSION_ESQUEMA == 11
    assert {"numero_albaran", "hora_carga"} <= {r[1] for r in c.execute("PRAGMA table_info(envios)")}
    c.close()


def test_migracion_v9_a_v10_anade_hora_carga_y_no_toca_los_datos(tmp_path: Path) -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    v10 = ",\n  -- v10: hora de carga (HH:MM) de este movimiento; dato interno, NO sale en el PDF\n  hora_carga TEXT);"
    assert v10 in sql
    s = Settings(_env_file=None, data_dir=tmp_path / "v9", secret_key="clave-de-pruebas-suficientemente-larga")
    c = connect(s)
    c.executescript(f"BEGIN;\n{sql.replace(v10, ');')}\nPRAGMA user_version = 9;\nCOMMIT;")
    assert "hora_carga" not in {r[1] for r in c.execute("PRAGMA table_info(envios)")}
    migrate(c)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 11
    assert "hora_carga" in {r[1] for r in c.execute("PRAGMA table_info(envios)")}
    migrate(c)  # idempotente
    c.close()


def test_lectura_guardada_antes_de_v10_sigue_valiendo() -> None:
    vieja = ExtraccionResult.vacio().model_dump()
    del vieja["hora_carga"]
    leida = ExtraccionResult.model_validate_json(json.dumps(vieja))
    assert leida.hora_carga.valor is None and leida.hora_carga.confianza == "baja"


@pytest.mark.parametrize("bruto, esperado", [
    ("15:33", "15:33"), ("9:05", "09:05"), ("15.33", "15:33"), ("15:33:10", "15:33"), (" 07h30 ", "07:30"),
    ("24:00", None), ("12:75", None), ("1533", None), ("", None), (None, None), ("sin hora", None),
])
def test_hora_de_carga_se_normaliza_a_hh_mm_o_se_descarta(bruto: str | None, esperado: str | None) -> None:
    from deca.models import EnvioForm, normalizar_hora

    assert normalizar_hora(bruto) == esperado
    assert EnvioForm(hora_carga=bruto).hora_carga == esperado


def test_la_hora_de_carga_cae_si_se_cuela_en_el_pdf(
    settings: Settings, usuario_oficina: Usuario, conn: sqlite3.Connection, hacer_form: Callable[..., Any],
) -> None:
    """Guardia de la guardia: el PDF lleva el nº de albarán y no la hora; si alguien añade la hora a una celda,
    este test debe notarlo (con un PDF real generado desde el servicio)."""
    from deca.models import EnvioForm

    form = hacer_form(envios=[EnvioForm(origen="Fontelo", destino="Castrolán", naturaleza="Trigo", peso_kg=30100,
                                        numero_albaran="GPX/100594", hora_carga="13:37")])
    borrador = decas.crear_borrador(conn, form, usuario_oficina, settings)
    deca = decas.generar(conn, settings, borrador.id, usuario_oficina)
    texto = _texto_pdf(settings.data_dir / (deca.ruta_pdf or ""))
    assert "GPX/100594" in texto and "13:37" not in _sin_marcas_de_tiempo(texto)

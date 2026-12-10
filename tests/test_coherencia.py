"""Avisos de coherencia con el histórico (propuesta B): marcan para la revisión humana, nunca corrigen."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx
from conftest import sobre_openrouter
from conftest_web import client, login  # noqa: F401  (fixtures)
from fastapi.testclient import TestClient

from deca.config import Settings
from deca.models import Cargador, Deca, DecaForm, EnvioForm, Usuario
from deca.services import coherencia, decas
from tests.conftest import jpeg

URL_OPENROUTER = "https://openrouter.test/api/v1/chat/completions"

CONOCIDOS: coherencia.Conocidos = {
    "origen": coherencia.catalogo(["TXPM Ríomar", "Puerto de Vigo, terminal de Guixar"]),
    "destino": coherencia.catalogo(["PIEJEM, Outeiro s/n, 36999 Fontelo (Pontevedra)",
                                    "Polígono Industrial de A Granxa, O Porriño", "GANADERÍA OS PRADOS, Castrolán"]),
    "naturaleza": coherencia.catalogo(["Harina de soja", "Maíz en grano"]),
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Lectura con OpenRouter simulado y máximo de carga útil de 20 000 kg (lo leen los tests del formulario)."""
    return settings.model_copy(update={
        "openrouter_api_key": "sk-or-prueba", "openrouter_base_url": "https://openrouter.test/api/v1",
        "peso_max_carga_kg": 20000.0,
    })


def _envio(**cambios: str) -> dict[str, str]:
    base = {"origen": "TXPM Ríomar", "destino": "Polígono Industrial de A Granxa, O Porriño",
            "naturaleza": "Harina de soja", "peso_kg": "24500", "magnitud_alternativa": ""}
    return base | cambios


def _revisar(peso_max: float | None = None, umbral: float = 0.8, **cambios: str) -> coherencia.Revision:
    return coherencia.revisar_envio(_envio(**cambios), CONOCIDOS, peso_max, umbral)


# ---------------------------------------------------------------- normalización y similitud

@pytest.mark.parametrize("texto,esperado", [
    ("Puerto de Ríomar", "riomar"),
    ("PUERTO DE RIOMAR", "riomar"),
    ("Porto de Ríomar", "riomar"),
    ("Terminal TXPM, Puerto de Ríomar", "txpm riomar"),
    ("T.X.P.M. - Ríomar", "txpm riomar"),
    ("Pol. Ind. A Granxa - O Porriño", "granxa porrino"),
    ("Polígono Industrial de A Granxa, O Porriño", "granxa porrino"),
    ("PIEJEM, Outeiro s/n, 36999 Fontelo (Pontevedra)", "piejem outeiro 36999 fontelo pontevedra"),
    ("HARINA DE SOJA 47%", "harina soja 47"),
    ("Puerto", ""),
])
def test_normalizar(texto: str, esperado: str) -> None:
    assert coherencia.normalizar(texto) == esperado


def test_similitud_es_simetrica_y_vale_1_si_un_texto_contiene_al_otro() -> None:
    a, b = "piejem outeiro fontelo", "piejem outeiro 36999 fontelo pontevedra"
    assert coherencia.similitud(a, b) == coherencia.similitud(b, a) == 1.0
    assert coherencia.similitud("vigo guixar", "riomar") < 0.5


def test_un_solo_termino_contenido_no_cuenta_como_contenido() -> None:
    # «Castrolán» o «Fontelo» están en muchas direcciones distintas: solo una palabra no identifica el lugar
    assert coherencia.similitud("castrolan", "ganaderia prados castrolan") < 0.8
    assert coherencia.similitud("fontelo", "piejem outeiro 36999 fontelo pontevedra") < 0.8
    assert coherencia.similitud("piejem fontelo", "piejem outeiro 36999 fontelo pontevedra") == 1.0


def test_las_palabras_compartidas_no_inflan_la_similitud() -> None:
    # Dos ganaderías del mismo pueblo comparten «ganaderia» y «castrolan»: decide lo que las distingue
    assert coherencia.similitud("ganaderia prados castrolan", "ganaderia pepe castrolan") < 0.5
    assert coherencia.similitud("granxa porrino", "granxa porino") >= 0.8  # una errata sí se parece


# ---------------------------------------------------------------- lugares y naturaleza

@pytest.mark.parametrize("campo,leido", [
    ("origen", "Terminal TXPM, Puerto de Ríomar"),
    ("origen", "T.X.P.M. - RIOMAR"),
    ("origen", "  txpm ríomar "),
    ("destino", "Pol. Ind. A Granxa - O Porriño"),
    ("destino", "POLIGONO A GRANXA, O PORRIÑO"),
    ("naturaleza", "HARINA DE SOJA"),
])
def test_misma_redaccion_normalizada_no_marca_nada(campo: str, leido: str) -> None:
    assert _revisar(**{campo: leido}) == coherencia.Revision()


@pytest.mark.parametrize("campo,leido,sugerido", [
    ("destino", "Piejem - Outeiro, Fontelo", "PIEJEM, Outeiro s/n, 36999 Fontelo (Pontevedra)"),
    ("destino", "PIEJEM Fontelo (Pontevedra)", "PIEJEM, Outeiro s/n, 36999 Fontelo (Pontevedra)"),
    ("origen", "Puerto de Vigo - Guixar (Bouzas)", "Puerto de Vigo, terminal de Guixar"),
    ("destino", "Pol. Ind. A Granxa - O Poriño", "Polígono Industrial de A Granxa, O Porriño"),  # errata de lectura
    ("naturaleza", "HARINA SOJA 47%", "Harina de soja"),
    ("naturaleza", "MAIZ GRANO NACIONAL", "Maíz en grano"),
])
def test_redaccion_parecida_sugiere_el_valor_conocido_sin_avisar(campo: str, leido: str, sugerido: str) -> None:
    r = _revisar(**{campo: leido})
    assert r.avisos == {} and r.sugerencias == {campo: sugerido}


@pytest.mark.parametrize("campo,leido", [
    ("origen", "Puerto de Ferrol"),
    ("destino", "Fontelo"),  # una sola palabra contenida en la dirección de Piejem: no basta
    ("destino", "Castrolán"),  # ídem con la ganadería de Castrolán
    ("destino", "GANADERÍA CASA PEPE, Castrolán"),  # otra ganadería del mismo pueblo: lugar distinto
    ("destino", "GANADERÍA PEPE, Castrolán"),
    ("destino", "Transportes López, Fontelo"),
    ("naturaleza", "Salvado de trigo"),
])
def test_lugar_distinto_avisa_sin_sugerir(campo: str, leido: str) -> None:
    assert _revisar(**{campo: leido}) == coherencia.Revision(avisos={campo: coherencia.NO_VISTO})


def test_umbral_configurable() -> None:
    leido = {"origen": "Puerto de Vigo, muelle de Guixar, Bouzas"}
    assert "origen" in _revisar(umbral=0.8, **leido).sugerencias
    estricto = _revisar(umbral=1.01, **leido)
    assert estricto.avisos == {"origen": coherencia.NO_VISTO} and estricto.sugerencias == {}


def test_campo_vacio_o_que_queda_vacio_al_normalizar_no_se_marca() -> None:
    # Que falte el dato ya lo dice la validación del art. 6; «Puerto» solo no se puede comparar
    assert _revisar(destino="", naturaleza="  ", origen="Puerto") == coherencia.Revision()


def test_sin_historico_de_un_campo_no_hay_aviso_de_no_visto() -> None:
    assert coherencia.revisar_envio(_envio(origen="Ferrol"), {}, None, 0.8) == coherencia.Revision()


# ---------------------------------------------------------------- peso

def test_peso_por_debajo_del_minimo_se_marca() -> None:
    # Mínimo fijo (no configurable): por debajo, casi siempre son toneladas escritas como kg
    for peso in ("0", "-5", "24,5", "99"):
        assert "toneladas" in _revisar(peso_kg=peso).avisos["peso_kg"], peso
    assert _revisar(peso_kg="100") == coherencia.Revision()


def test_peso_por_encima_del_maximo_de_carga_util_se_marca() -> None:
    aviso = _revisar(peso_max=30000, peso_kg="60000").avisos["peso_kg"]
    assert "30000" in aviso and "carga útil" in aviso
    assert _revisar(peso_max=30000, peso_kg="30000") == coherencia.Revision()
    assert _revisar(peso_max=30000, peso_kg="24.500") == coherencia.Revision()  # punto de miles


def test_sin_maximo_configurado_no_hay_aviso_de_maximo() -> None:
    assert _revisar(peso_kg="60000") == coherencia.Revision()


def test_otra_magnitud_no_avisa_del_peso() -> None:
    # Art. 6.d: peso u otra magnitud; con magnitud alternativa el peso no se comprueba
    assert _revisar(peso_max=30000, peso_kg="", magnitud_alternativa="2 palés") == coherencia.Revision()
    assert _revisar(peso_max=30000, peso_kg="90000", magnitud_alternativa="2 palés") == coherencia.Revision()


def test_peso_vacio_o_no_numerico_no_avisa() -> None:
    assert _revisar(peso_max=30000, peso_kg="") == coherencia.Revision()
    assert _revisar(peso_max=30000, peso_kg="abc") == coherencia.Revision()


def test_nunca_modifica_el_envio() -> None:
    envio = _envio(origen="Puerto de Vigo, muelle de Guixar", destino="Puerto de Ferrol", peso_kg="60000")
    copia = dict(envio)
    coherencia.revisar_envio(envio, CONOCIDOS, 30000, 0.8)
    assert envio == copia


def test_app_js_no_recalcula_limites_de_peso(
    login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    """Una sola regla de peso, la del servidor: el ``confirm`` antes de generar lista lo marcado con
    ``data-aviso`` y no lleva límites propios."""
    c = login("ana", "1234")
    html = c.get(c.post("/decas/nuevo/manual").headers["location"]).text
    assert "data-peso-min" not in html and "data-peso-max" not in html
    js = c.get("/static/app.js").text
    assert "pesoKg" not in js and "data-peso" not in js and "[data-aviso]" in js


def test_conocidos_salen_de_deca_confirmados_y_del_csv(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, tmp_path: Path,
    hacer_form: Callable[..., DecaForm], deca_generado: Callable[..., Deca],
) -> None:
    deca_generado(envios=[EnvioForm(origen="Puerto de RÍOMAR", destino="Castrolán", naturaleza="Harina de soja",
                                    peso_kg=24500)])
    decas.crear_borrador(conn, hacer_form(envios=[EnvioForm(origen="Origen del borrador", destino="X",
                                                            naturaleza="Y", peso_kg=1)]), usuario_oficina, settings)
    csv = tmp_path / "destinos.csv"
    csv.write_text("destino\n\"FONTELO, rúa K\"\n", encoding="utf-8")
    c = decas.valores_conocidos(conn, fichero_destinos=csv)
    # Por campo, clave normalizada → grafía tal cual, para enseñarla como sugerencia
    assert c == {"origen": {"riomar": "Puerto de RÍOMAR"},
                 "destino": {"castrolan": "Castrolán", "fontelo k": "FONTELO, rúa K"},
                 "naturaleza": {"harina soja": "Harina de soja"}}


# ---------------------------------------------------------------- en el formulario (web)

def _respuesta_modelo(**cambios: str) -> dict[str, object]:
    campos: dict[str, object] = {
        "origen": {"valor": "Puerto de Vigo", "confianza": "alta"},
        "destino": {"valor": "Fontelo", "confianza": "alta"},
        "naturaleza": {"valor": "Soja a granel", "confianza": "alta"},
        "peso_kg": {"valor": "24500", "confianza": "alta"},
        "cargador_texto": {"valor": None, "confianza": "baja"},
        "fecha": {"valor": None, "confianza": "baja"},
        "notas": None,
    } | {c: {"valor": v, "confianza": "alta"} for c, v in cambios.items()}
    return sobre_openrouter(campos)


def _input(html: str, nombre: str) -> str:
    m = re.search(rf'<input name="{nombre}"[^>]*>', html, re.DOTALL)
    assert m, nombre
    return m.group(0)


def test_formulario_marca_lo_no_visto_sin_cambiar_el_valor_y_deja_generar(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador, deca_generado: Callable[..., Deca], conductor_asignado: Usuario,
) -> None:
    deca_generado(envios=[EnvioForm(origen="PUERTO DE VIGO", destino="Castrolán", naturaleza="Maíz", peso_kg=24000)])
    c = login("ana", "1234")
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(200, json=_respuesta_modelo()))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", jpeg(), "image/jpeg"))])
    assert r.status_code == 303
    deca_id = int(re.search(r"/decas/(\d+)", r.headers["location"]).group(1))  # type: ignore[union-attr]

    html = c.get(f"/decas/{deca_id}/editar").text
    assert "data-aviso" not in _input(html, "envio_origen")  # ya usado (otra grafía)
    for campo, valor in (("destino", "Fontelo"), ("naturaleza", "Soja a granel"), ("peso_kg", "24500")):
        marcado = _input(html, f"envio_{campo}")
        assert "data-aviso" in marcado and f'value="{valor}' in marcado  # marca, pero el valor es el leído
    assert html.count('data-aviso-nota') == 3 and "20000 kg de carga útil" in html

    # El aviso no bloquea: con un cargador elegido y la matrícula, se genera
    datos = {"conductor_id": str(conductor_asignado.id), "cargador_id": str(cargador.id),
             "fecha_transporte": "2026-10-05", "matricula_tractora": "1234KLM",
             "matricula_semirremolque": "R9876BCD", "autorizacion_especial": "", "observaciones": "",
             "envio_origen": ["Puerto de Vigo"], "envio_destino": ["Fontelo"], "envio_naturaleza": ["Soja a granel"],
             "envio_peso_kg": ["24500"], "envio_magnitud_alternativa": [""], "envio_foto_id": [""],
             "envio_numero_albaran": [""], "envio_hora_carga": [""]}
    r = c.post(f"/decas/{deca_id}/generar", data=datos)
    assert r.status_code == 303, re.findall(r"<li>(.*?)</li>", r.text)
    assert decas.obtener(conn, deca_id)[0].estado == "generado"


def test_linea_manual_guardada_se_marca_igual_que_una_leida(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador, deca_generado: Callable[..., Deca], conductor_asignado: Usuario,
) -> None:
    deca_generado(envios=[EnvioForm(origen="Vigo", destino="Castrolán", naturaleza="Maíz", peso_kg=24000)])
    c = login("ana", "1234")
    editar = c.post("/decas/nuevo/manual").headers["location"]
    assert "data-aviso" not in c.get(editar).text  # línea vacía: nada que comparar

    datos = {"conductor_id": str(conductor_asignado.id), "cargador_id": str(cargador.id),
             "fecha_transporte": "2026-10-05", "matricula_tractora": "1234KLM", "matricula_semirremolque": "",
             "autorizacion_especial": "", "observaciones": "", "envio_origen": ["Vigo"],
             "envio_destino": ["Castrolán"], "envio_naturaleza": ["Maíz"], "envio_peso_kg": ["25"],
             "envio_magnitud_alternativa": [""], "envio_foto_id": [""], "envio_numero_albaran": [""],
             "envio_hora_carga": [""]}
    assert c.post(editar, data=datos).status_code == 303
    html = c.get(editar).text
    peso = _input(html, "envio_peso_kg")
    assert "data-aviso" in peso and 'value="25' in peso and "¿eran toneladas?" in html  # marca, el valor se queda
    assert "data-aviso" not in _input(html, "envio_origen")  # «Vigo» ya usado: sin aviso


def test_formulario_sugiere_el_valor_parecido_sin_sustituir_el_leido(
    login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador, deca_generado: Callable[..., Deca],
) -> None:
    conocido = "PIEJEM, Outeiro s/n, 36999 Fontelo (Pontevedra)"
    deca_generado(envios=[EnvioForm(origen="Puerto de Vigo", destino=conocido, naturaleza="Soja a granel",
                                    peso_kg=24000)])
    c = login("ana", "1234")
    with respx.mock(assert_all_called=True) as mock:
        respuesta = httpx.Response(200, json=_respuesta_modelo(destino="Piejem - Fontelo"))
        mock.post(URL_OPENROUTER).mock(return_value=respuesta)
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", jpeg(), "image/jpeg"))])
    html = c.get(r.headers["location"]).text
    destino = _input(html, "envio_destino")
    assert 'value="Piejem - Fontelo"' in destino and "data-aviso" not in destino  # lo leído, sin aviso
    boton = re.search(r'<button type="button" class="sugerencia" data-sugerencia="([^"]*)">([^<]*)</button>', html)
    assert boton and boton.group(1) == conocido and boton.group(2) == f"¿{conocido}?"
    assert html.count("data-sugerencia=") == 1  # origen y naturaleza ya usados tal cual: ni aviso ni sugerencia


def test_otra_magnitud_no_marca_el_peso_en_el_formulario(
    conn: sqlite3.Connection, login: Callable[[str, str], TestClient],  # noqa: F811
    usuario_oficina: Usuario, cargador: Cargador,
) -> None:
    c = login("ana", "1234")
    with respx.mock(assert_all_called=True) as mock:
        mock.post(URL_OPENROUTER).mock(return_value=httpx.Response(200, json=_respuesta_modelo()))
        r = c.post("/decas/nuevo/foto", files=[("fotos", ("albaran.jpg", jpeg(), "image/jpeg"))])
    deca_id = int(re.search(r"/decas/(\d+)", r.headers["location"]).group(1))  # type: ignore[union-attr]
    assert "data-aviso" in _input(c.get(f"/decas/{deca_id}/editar").text, "envio_peso_kg")  # 24500 > 20000

    # Art. 6.d: con otra magnitud en la línea, el peso no se comprueba (ni aquí ni en el confirm de app.js,
    # que solo lista lo marcado; lo prueba tests/e2e/test_confirm_peso.py)
    conn.execute("UPDATE envios SET magnitud_alternativa = '2 contenedores' WHERE deca_id = ?", (deca_id,))
    conn.commit()
    html = c.get(f"/decas/{deca_id}/editar").text
    assert "data-aviso" not in _input(html, "envio_peso_kg") and "carga útil" not in html


def test_anadir_envio_no_copia_el_aviso_de_modelo_de_respaldo() -> None:
    """«Añadir envío» clona la primera línea: las notas de su lectura (también «leído con el modelo de respaldo»,
    ``data-aviso-respaldo`` en ``decas/form.html``) no son de la línea nueva."""
    import re
    from pathlib import Path

    js = (Path(__file__).parents[1] / "deca/web/static/app.js").read_text(encoding="utf-8")
    [selector] = re.findall(r'copia\.querySelectorAll\("(\[data-aviso-nota\][^"]*)"\)', js)
    assert "[data-aviso-respaldo]" in selector

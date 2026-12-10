"""Tests de la extracción con OpenRouter (sin red: respx) y de la fusión de resultados."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from deca.config import Settings
from deca.extraccion import (
    JSON_SCHEMA,
    CampoExtraido,
    ExtraccionResult,
    extraer_campos,
    fusionar,
)
from deca.extraccion.openrouter import normalizar_peso

URL = "https://openrouter.test/api/v1/chat/completions"
IMAGEN = b"\xff\xd8\xff\xe0jpeg-falso-de-prueba\xff\xd9"
CAMPOS = ("origen", "destino", "naturaleza", "peso_kg", "cargador_texto", "fecha")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        base_url="https://deca.test",
        openrouter_api_key="sk-or-prueba",
        openrouter_model="google/gemini-2.5-flash",
        openrouter_base_url="https://openrouter.test/api/v1",
    )


def _contenido_modelo(**cambios: Any) -> dict[str, Any]:
    datos: dict[str, Any] = {
        "origen": {"valor": "Puerto de Vigo, Muelle de Guixar", "confianza": "alta"},
        "destino": {"valor": "Polígono A Granxa, O Porriño", "confianza": "media"},
        "naturaleza": {"valor": "Bobinas de acero", "confianza": "alta"},
        "peso_kg": {"valor": "24000", "confianza": "alta"},
        "cargador_texto": {"valor": "Transitarios del Atlántico S.A.", "confianza": "media"},
        "fecha": {"valor": "2026-10-05", "confianza": "baja"},
    }
    datos.update(cambios)
    return datos


def _respuesta(contenido: str, usage: dict[str, int] | None = None) -> httpx.Response:
    cuerpo: dict[str, Any] = {"choices": [{"message": {"role": "assistant", "content": contenido}}]}
    if usage is not None:
        cuerpo["usage"] = usage
    return httpx.Response(200, json=cuerpo)


def _todos_vacios(r: ExtraccionResult) -> bool:
    return all(getattr(r, c).valor is None and getattr(r, c).confianza == "baja" for c in CAMPOS)


# --- Esquema -----------------------------------------------------------------


def test_json_schema_estricto() -> None:
    assert JSON_SCHEMA["type"] == "object"
    assert JSON_SCHEMA["additionalProperties"] is False
    assert set(JSON_SCHEMA["required"]) == set(JSON_SCHEMA["properties"])
    assert set(CAMPOS) <= set(JSON_SCHEMA["properties"])
    campo = JSON_SCHEMA["properties"]["origen"]
    assert campo["additionalProperties"] is False
    assert set(campo["required"]) == {"valor", "confianza"}
    assert campo["properties"]["confianza"]["enum"] == ["alta", "media", "baja"]
    assert set(campo["properties"]["valor"]["type"]) == {"string", "null"}
    # Nunca se pide NIF ni domicilio a partir de la foto
    assert not any("nif" in k or "domicilio" in k for k in JSON_SCHEMA["properties"])


def test_vacio() -> None:
    r = ExtraccionResult.vacio(error="fallo", modelo="m")
    assert _todos_vacios(r)
    assert r.error == "fallo"
    assert r.modelo == "m"


# --- Petición ----------------------------------------------------------------


@respx.mock
def test_peticion_lleva_zdr_esquema_estricto_imagen_y_temperatura(settings: Settings) -> None:
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    extraer_campos(IMAGEN, settings)
    assert ruta.call_count == 1
    peticion = ruta.calls.last.request
    assert peticion.headers["Authorization"] == "Bearer sk-or-prueba"
    assert peticion.headers["HTTP-Referer"] == "https://deca.test"
    assert peticion.headers["X-Title"] == "DeCA"
    body = json.loads(peticion.content)
    assert body["model"] == "google/gemini-2.5-flash"
    assert body["provider"]["zdr"] is True
    assert body["temperature"] == 0
    assert body["max_tokens"] == 6000
    rf = body["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "deca_extraccion"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"] == JSON_SCHEMA
    mensajes = body["messages"]
    assert mensajes[0]["role"] == "system"
    assert "null" in mensajes[0]["content"]
    # Origen según el código de almacén y su leyenda; destino con nombre del cliente
    assert '"ALM"' in mensajes[0]["content"] and "SU dirección" in mensajes[0]["content"]
    assert "nombre seguido del domicilio" in mensajes[0]["content"]
    assert "Pistas de esta instalación" not in mensajes[0]["content"]  # sin EXTRACCION_PISTAS, prompt genérico
    usuario = mensajes[1]
    assert usuario["role"] == "user"
    tipos = [p["type"] for p in usuario["content"]]
    assert tipos == ["text", "image_url"]
    url_imagen = usuario["content"][1]["image_url"]["url"]
    assert url_imagen == "data:image/jpeg;base64," + base64.b64encode(IMAGEN).decode("ascii")


@respx.mock
def test_las_pistas_de_la_instalacion_van_al_final_del_prompt(settings: Settings) -> None:
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    pistas = "Los albaranes de Piensos Ejemplo traen «HORA ENT.» y «HORA SAL.»."
    extraer_campos(IMAGEN, settings.model_copy(update={"extraccion_pistas": f"  {pistas}\n"}))
    sistema = json.loads(ruta.calls.last.request.content)["messages"][0]["content"]
    assert sistema.startswith("Eres un lector") and sistema.endswith(f"Pistas de esta instalación:\n{pistas}")


# --- Respuestas --------------------------------------------------------------


@respx.mock
def test_respuesta_valida_devuelve_campos_y_confianzas(settings: Settings) -> None:
    respx.post(URL).mock(
        return_value=_respuesta(json.dumps(_contenido_modelo()), usage={"total_tokens": 1234})
    )
    r = extraer_campos(IMAGEN, settings)
    assert r.error is None
    assert r.modelo == "google/gemini-2.5-flash"
    assert r.origen == CampoExtraido(valor="Puerto de Vigo, Muelle de Guixar", confianza="alta")
    assert r.destino.confianza == "media"
    assert r.naturaleza.valor == "Bobinas de acero"
    assert r.peso_kg.valor == "24000"
    assert r.cargador_texto.valor == "Transitarios del Atlántico S.A."
    assert r.fecha == CampoExtraido(valor="2026-10-05", confianza="baja")


@respx.mock
@pytest.mark.parametrize("bruto, esperado", [(True, True), (False, False), ("sí", False), (None, False)])
def test_tiene_qr_solo_si_el_modelo_dice_true(settings: Settings, bruto: object, esperado: bool) -> None:
    """``tiene_qr``: se ve algún QR en el documento (aunque no se lea). Cualquier cosa que no sea un
    booleano verdadero cuenta como falso; una lectura antigua sin el campo también."""
    contenido = _contenido_modelo()
    contenido["tiene_qr"] = bruto
    respx.post(URL).mock(return_value=_respuesta(json.dumps(contenido)))
    assert extraer_campos(IMAGEN, settings).tiene_qr is esperado


@respx.mock
@pytest.mark.parametrize("bruto, esperado", [(True, True), (False, False), ("sí", False), (None, False)])
def test_tiene_qr_deca_solo_si_el_modelo_dice_true(settings: Settings, bruto: object, esperado: bool) -> None:
    """``tiene_qr_deca``: se ve el QR rotulado «DeCA». Solo un booleano verdadero cuenta."""
    contenido = _contenido_modelo()
    contenido["tiene_qr_deca"] = bruto
    respx.post(URL).mock(return_value=_respuesta(json.dumps(contenido)))
    assert extraer_campos(IMAGEN, settings).tiene_qr_deca is esperado


def test_tiene_qr_deca_es_booleano_obligatorio_del_esquema_y_falso_por_defecto() -> None:
    assert "tiene_qr_deca" in JSON_SCHEMA["required"]
    assert JSON_SCHEMA["properties"]["tiene_qr_deca"]["type"] == "boolean"
    assert ExtraccionResult.vacio().tiene_qr_deca is False


def test_tiene_qr_es_booleano_obligatorio_del_esquema_y_falso_por_defecto() -> None:
    assert "tiene_qr" in JSON_SCHEMA["required"] and JSON_SCHEMA["properties"]["tiene_qr"]["type"] == "boolean"
    assert ExtraccionResult.vacio().tiene_qr is False


@respx.mock
def test_respuesta_con_fences_json(settings: Settings) -> None:
    contenido = "```json\n" + json.dumps(_contenido_modelo()) + "\n```"
    respx.post(URL).mock(return_value=_respuesta(contenido))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is None
    assert r.origen.valor == "Puerto de Vigo, Muelle de Guixar"


@respx.mock
def test_confianza_fuera_de_enum_y_valor_no_string_se_degradan(settings: Settings) -> None:
    contenido = _contenido_modelo(
        origen={"valor": "Vigo", "confianza": "altísima"},
        destino={"valor": 42, "confianza": "alta"},
        naturaleza="texto suelto",
    )
    del contenido["fecha"]
    respx.post(URL).mock(return_value=_respuesta(json.dumps(contenido)))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is None
    assert r.origen == CampoExtraido(valor="Vigo", confianza="baja")
    assert r.destino == CampoExtraido(valor=None, confianza="baja")
    assert r.naturaleza == CampoExtraido(valor=None, confianza="baja")
    assert r.fecha == CampoExtraido(valor=None, confianza="baja")
    assert r.peso_kg.valor == "24000"


@respx.mock
def test_peso_se_normaliza_tras_la_respuesta(settings: Settings) -> None:
    contenido = _contenido_modelo(peso_kg={"valor": "12,5 t", "confianza": "media"})
    respx.post(URL).mock(return_value=_respuesta(json.dumps(contenido)))
    r = extraer_campos(IMAGEN, settings)
    assert r.peso_kg == CampoExtraido(valor="12500", confianza="media")


@respx.mock
def test_peso_no_numerico_queda_nulo_y_baja(settings: Settings) -> None:
    contenido = _contenido_modelo(peso_kg={"valor": "según báscula", "confianza": "alta"})
    respx.post(URL).mock(return_value=_respuesta(json.dumps(contenido)))
    r = extraer_campos(IMAGEN, settings)
    assert r.peso_kg == CampoExtraido(valor=None, confianza="baja")


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("12.500", "12500"),
        ("12500", "12500"),
        ("12500 kg", "12500"),
        ("12.500 KG", "12500"),
        ("12,5 t", "12500"),
        ("12.5 t", "12500"),
        ("1.234.567", "1234567"),
        ("12500,5", "12500.5"),
        ("0,8 Tm", "800"),
        ("24 toneladas", "24000"),
        ("", None),
        ("abc", None),
        ("-5", None),
        ("0", None),
    ],
)
def test_normalizar_peso(entrada: str, esperado: str | None) -> None:
    assert normalizar_peso(entrada) == esperado


@respx.mock
def test_http_500_devuelve_error_y_campos_vacios(settings: Settings) -> None:
    respx.post(URL).mock(return_value=httpx.Response(500, text="boom"))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is not None and "500" in r.error
    assert _todos_vacios(r)


@respx.mock
def test_timeout_devuelve_error(settings: Settings) -> None:
    respx.post(URL).mock(side_effect=httpx.TimeoutException("tiempo agotado"))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is not None
    assert _todos_vacios(r)


@respx.mock
def test_error_de_conexion_devuelve_error(settings: Settings) -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("sin red"))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is not None
    assert _todos_vacios(r)


@respx.mock
def test_json_invalido_devuelve_error(settings: Settings) -> None:
    respx.post(URL).mock(return_value=_respuesta("no soy json {"))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is not None
    assert _todos_vacios(r)


@respx.mock
def test_respuesta_cortada_por_limite_de_tokens_lo_dice(settings: Settings) -> None:
    """Un JSON cortado (modelos que razonan dentro de max_tokens) no se disfraza de «respuesta no válida»."""
    cuerpo = {"choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{\n "origen": {'}}],
              "usage": {"completion_tokens": 800}}
    respx.post(URL).mock(return_value=httpx.Response(200, json=cuerpo))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is not None and "límite de tokens" in r.error
    assert _todos_vacios(r)


@respx.mock
@pytest.mark.parametrize("razon", ["length", "stop"])
def test_json_completo_se_lee_aunque_el_proveedor_diga_length(settings: Settings, razon: str) -> None:
    """Solo se informa del corte si el JSON no se pudo leer: «length» justo al terminar no tira la foto."""
    cuerpo = {"choices": [{"finish_reason": razon,
                           "message": {"role": "assistant", "content": json.dumps(_contenido_modelo())}}]}
    respx.post(URL).mock(return_value=httpx.Response(200, json=cuerpo))
    assert extraer_campos(IMAGEN, settings).error is None


@respx.mock
def test_choice_nulo_es_respuesta_no_valida(settings: Settings) -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, json={"choices": [None]}))
    r = extraer_campos(IMAGEN, settings)
    assert r.error == "Respuesta del modelo no válida"


@respx.mock
def test_respuesta_sin_choices_devuelve_error(settings: Settings) -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": {"message": "x"}}))
    r = extraer_campos(IMAGEN, settings)
    assert r.error is not None
    assert _todos_vacios(r)


@respx.mock(assert_all_called=False)
def test_sin_clave_no_hay_llamada_de_red(settings: Settings) -> None:
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    settings.openrouter_api_key = ""
    r = extraer_campos(IMAGEN, settings)
    assert ruta.call_count == 0
    assert len(respx.calls) == 0
    assert r.error == "Falta OPENROUTER_API_KEY"
    assert _todos_vacios(r)


@respx.mock
def test_usa_el_cliente_inyectado(settings: Settings) -> None:
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    with httpx.Client() as client:
        r = extraer_campos(IMAGEN, settings, client=client)
        assert not client.is_closed  # no se cierra un cliente que no es nuestro
    assert ruta.call_count == 1
    assert r.error is None


def test_log_no_contiene_imagen_ni_clave(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG", logger="deca.extraccion")
    with respx.mock:
        respx.post(URL).mock(
            return_value=_respuesta(json.dumps(_contenido_modelo()), usage={"total_tokens": 99})
        )
        extraer_campos(IMAGEN, settings)
    texto = caplog.text
    assert "sk-or-prueba" not in texto
    assert base64.b64encode(IMAGEN).decode("ascii") not in texto
    assert "99" in texto


# --- Fusión ------------------------------------------------------------------


def _resultado(modelo: str = "m1", notas: str | None = None, **campos: CampoExtraido) -> ExtraccionResult:
    base = ExtraccionResult.vacio(modelo=modelo)
    return base.model_copy(update={"notas": notas, **campos})


def test_fusionar_prefiere_mayor_confianza_con_valor() -> None:
    a = _resultado(
        origen=CampoExtraido(valor="Vigo", confianza="baja"),
        destino=CampoExtraido(valor=None, confianza="baja"),
        notas="primera",
    )
    b = _resultado(
        modelo="m2",
        origen=CampoExtraido(valor="Puerto de Vigo", confianza="alta"),
        destino=CampoExtraido(valor="Ourense", confianza="media"),
        notas="segunda",
    )
    r = fusionar([a, b])
    assert r.origen == CampoExtraido(valor="Puerto de Vigo", confianza="alta")
    assert r.destino == CampoExtraido(valor="Ourense", confianza="media")
    assert r.naturaleza == CampoExtraido(valor=None, confianza="baja")
    assert r.modelo == "m1"
    assert r.notas is not None and "primera" in r.notas and "segunda" in r.notas


def test_fusionar_empate_se_queda_con_el_primero() -> None:
    a = _resultado(origen=CampoExtraido(valor="A", confianza="media"))
    b = _resultado(origen=CampoExtraido(valor="B", confianza="media"))
    assert fusionar([a, b]).origen.valor == "A"


def test_fusionar_valor_nulo_con_alta_no_gana_a_valor_con_baja() -> None:
    a = _resultado(origen=CampoExtraido(valor=None, confianza="alta"))
    b = _resultado(origen=CampoExtraido(valor="Vigo", confianza="baja"))
    assert fusionar([a, b]).origen == CampoExtraido(valor="Vigo", confianza="baja")


def test_fusionar_uno_solo_y_lista_vacia() -> None:
    a = _resultado(origen=CampoExtraido(valor="A", confianza="alta"), notas="n")
    assert fusionar([a]) == a
    vacio = fusionar([])
    assert _todos_vacios(vacio)
    assert vacio.error is not None


def test_fusionar_ignora_resultados_con_error_si_hay_alguno_bueno() -> None:
    malo = ExtraccionResult.vacio(error="timeout", modelo="m1")
    bueno = _resultado(origen=CampoExtraido(valor="Vigo", confianza="alta"))
    r = fusionar([malo, bueno])
    assert r.origen.valor == "Vigo"
    assert r.error is None


def test_fusionar_todos_con_error_conserva_error() -> None:
    r = fusionar([ExtraccionResult.vacio(error="e1"), ExtraccionResult.vacio(error="e2")])
    assert r.error is not None and "e1" in r.error
    assert _todos_vacios(r)


@respx.mock
def test_hora_de_carga_nunca_se_ofrece_con_confianza_alta(settings: Settings) -> None:
    """El modelo lee mal las horas impresas (15:33 → 18:38 con «alta»): se ofrece solo como sugerencia «baja»."""
    contenido = _contenido_modelo(hora_carga={"valor": "15:33", "confianza": "alta"})
    respx.post(URL).mock(return_value=_respuesta(json.dumps(contenido)))
    r = extraer_campos(IMAGEN, settings)
    assert r.hora_carga == CampoExtraido(valor="15:33", confianza="baja")


@respx.mock
def test_hora_de_carga_ausente_es_null(settings: Settings) -> None:
    respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    assert extraer_campos(IMAGEN, settings).hora_carga == CampoExtraido(valor=None, confianza="baja")


# ---------------------------------------------------------------- reintento con modelo de respaldo

RESPALDO = "google/gemini-3.5-flash"


@pytest.fixture
def con_respaldo(settings: Settings) -> Settings:
    return settings.model_copy(update={"openrouter_model_respaldo": RESPALDO})


def _modelos(ruta: respx.Route) -> list[str]:
    return [json.loads(c.request.content)["model"] for c in ruta.calls]


@respx.mock
def test_timeout_reintenta_con_el_modelo_de_respaldo(con_respaldo: Settings) -> None:
    ruta = respx.post(URL).mock(side_effect=[httpx.ReadTimeout("lento"),
                                             _respuesta(json.dumps(_contenido_modelo()))])
    r = extraer_campos(IMAGEN, con_respaldo)
    assert _modelos(ruta) == ["google/gemini-2.5-flash", RESPALDO]
    assert r.error is None and r.modelo == RESPALDO and r.peso_kg.valor == "24000"


@pytest.mark.parametrize("fallo", [
    httpx.Response(500), httpx.Response(503), httpx.Response(429),
    _respuesta("esto no es json"),
    httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"origen":'}}]}),
])
@respx.mock
def test_errores_transitorios_reintentan(con_respaldo: Settings, fallo: httpx.Response) -> None:
    ruta = respx.post(URL).mock(side_effect=[fallo, _respuesta(json.dumps(_contenido_modelo()))])
    r = extraer_campos(IMAGEN, con_respaldo)
    assert ruta.call_count == 2 and r.error is None and r.modelo == RESPALDO


@respx.mock
def test_error_de_conexion_reintenta(con_respaldo: Settings) -> None:
    ruta = respx.post(URL).mock(side_effect=[httpx.ConnectError("sin red"),
                                             _respuesta(json.dumps(_contenido_modelo()))])
    assert extraer_campos(IMAGEN, con_respaldo).error is None and ruta.call_count == 2


@pytest.mark.parametrize("estado", [400, 401, 402, 403])
@respx.mock
def test_error_de_peticion_no_reintenta(con_respaldo: Settings, estado: int) -> None:
    # Sin «reasoning» en el body, un 4xx es de la petición: ni se repite ni pasa al respaldo
    ruta = respx.post(URL).mock(return_value=httpx.Response(estado))
    r = extraer_campos(IMAGEN, con_respaldo.model_copy(update={"openrouter_reasoning_effort": ""}))
    assert ruta.call_count == 1 and r.error is not None and str(estado) in r.error


@respx.mock
def test_sin_respaldo_configurado_un_solo_intento(settings: Settings) -> None:
    assert settings.openrouter_model_respaldo == ""
    ruta = respx.post(URL).mock(return_value=httpx.Response(500))
    r = extraer_campos(IMAGEN, settings)
    assert ruta.call_count == 1 and r.error is not None


@respx.mock
def test_dos_fallos_devuelven_vacio_con_el_error(con_respaldo: Settings) -> None:
    ruta = respx.post(URL).mock(side_effect=[httpx.Response(500), httpx.ReadTimeout("lento")])
    r = extraer_campos(IMAGEN, con_respaldo)
    assert ruta.call_count == 2 and r.error is not None and r.origen.valor is None


@respx.mock
def test_lectura_del_respaldo_va_toda_en_baja_y_marcada(con_respaldo: Settings) -> None:
    contenido = _contenido_modelo(numero_albaran={"valor": "GPX/100001", "confianza": "alta"})
    respx.post(URL).mock(side_effect=[httpx.Response(429), _respuesta(json.dumps(contenido))])
    r = extraer_campos(IMAGEN, con_respaldo)
    assert r.respaldo is True and r.modelo == RESPALDO
    # Los valores se conservan; solo baja la confianza, también la del nº de albarán («alta» en el modelo)
    assert r.origen.valor == "Puerto de Vigo, Muelle de Guixar" and r.numero_albaran.valor == "GPX/100001"
    assert {getattr(r, c).confianza for c in ("origen", "destino", "naturaleza", "peso_kg", "numero_albaran",
                                              "hora_carga", "cargador_texto", "fecha")} == {"baja"}
    guardado = ExtraccionResult.model_validate_json(r.model_dump_json())  # lo que va a fotos.extraccion_json
    assert guardado.respaldo is True and guardado.modelo == RESPALDO


@respx.mock
def test_lectura_del_principal_no_va_marcada(con_respaldo: Settings) -> None:
    respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    r = extraer_campos(IMAGEN, con_respaldo)
    assert r.respaldo is False and r.origen.confianza == "alta"


@respx.mock
def test_sin_effort_mismo_modelo_no_es_respaldo(con_respaldo: Settings) -> None:
    respx.post(URL).mock(side_effect=[httpx.Response(400, text="reasoning not supported"),
                                      _respuesta(json.dumps(_contenido_modelo()))])
    r = extraer_campos(IMAGEN, con_respaldo)
    assert r.respaldo is False and r.origen.confianza == "alta"


def _linea_lectura(caplog: pytest.LogCaptureFixture) -> str:
    lineas = [x.getMessage() for x in caplog.records if x.getMessage().startswith("Lectura de foto:")]
    assert len(lineas) == 1, lineas
    return lineas[0]


@respx.mock
def test_log_de_la_lectura_dice_modelo_429_y_reintento_sin_datos(
    con_respaldo: Settings, caplog: pytest.LogCaptureFixture,
) -> None:
    respx.post(URL).mock(side_effect=[httpx.Response(429), _respuesta(json.dumps(_contenido_modelo()))])
    with caplog.at_level("INFO", logger="deca.extraccion"):
        extraer_campos(IMAGEN, con_respaldo)
    linea = _linea_lectura(caplog)
    assert f"modelo={RESPALDO}" in linea and "respaldo=sí" in linea and "http_429=sí" in linea
    assert "reintentos=respaldo" in linea and "resultado=ok" in linea
    todo = " ".join(x.getMessage() for x in caplog.records)
    for dato in ("Vigo", "Porriño", "Bobinas", "24000", "Transitarios"):
        assert dato not in todo


@respx.mock
def test_log_de_la_lectura_sin_incidencias(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    with caplog.at_level("INFO", logger="deca.extraccion"):
        extraer_campos(IMAGEN, settings)
    linea = _linea_lectura(caplog)
    assert "modelo=google/gemini-2.5-flash" in linea and "respaldo=no" in linea and "http_429=no" in linea
    assert "reintentos=ninguno" in linea


@respx.mock
def test_log_de_la_lectura_fallida_con_429(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    respx.post(URL).mock(return_value=httpx.Response(429))
    with caplog.at_level("INFO", logger="deca.extraccion"):
        extraer_campos(IMAGEN, settings)
    linea = _linea_lectura(caplog)
    assert "http_429=sí" in linea and "resultado=El servicio de lectura respondió HTTP 429" in linea


def _timeouts_por_intento(monkeypatch: pytest.MonkeyPatch, ajustes: Settings, agotados: int) -> list[float]:
    """Timeout que recibe cada intento. Los ``agotados`` primeros consumen su timeout entero en un reloj falso
    (lo único que avanza el tiempo) y lanzan ``ReadTimeout``; el siguiente responde bien."""
    ahora = [0.0]
    monkeypatch.setattr("deca.extraccion.openrouter.time.monotonic", lambda: ahora[0])
    timeouts: list[float] = []

    class Cliente:
        def post(self, url: str, **kw: Any) -> httpx.Response:
            timeouts.append(kw["timeout"])
            if len(timeouts) <= agotados:
                ahora[0] += kw["timeout"]
                raise httpx.ReadTimeout("lento")
            return _respuesta(json.dumps(_contenido_modelo()))

    extraer_campos(IMAGEN, ajustes, client=Cliente())  # type: ignore[arg-type]
    return timeouts


def test_principal_30_s_y_el_respaldo_el_resto_del_presupuesto(
    con_respaldo: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Intento principal ≤ ``openrouter_timeout_principal_s``; el respaldo, lo que quede hasta el presupuesto
    (los dos antes del corte de 90 s de nginx)."""
    assert con_respaldo.openrouter_timeout_principal_s == 30.0 and con_respaldo.openrouter_presupuesto_s == 80.0
    assert _timeouts_por_intento(monkeypatch, con_respaldo, agotados=1) == [30.0, 50.0]


def test_principal_configurable(con_respaldo: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    ajustes = con_respaldo.model_copy(update={"openrouter_timeout_principal_s": 20.0})
    assert _timeouts_por_intento(monkeypatch, ajustes, agotados=1) == [20.0, 60.0]


def test_sin_respaldo_el_unico_intento_conserva_el_timeout_completo(
    settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sin reintento posible, cortar a 30 s solo perdería lecturas lentas (máx. medido en producción: 48 s)
    assert _timeouts_por_intento(monkeypatch, settings, agotados=2) == [settings.openrouter_timeout_s]


def test_sin_margen_no_se_reintenta(con_respaldo: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    ajustes = con_respaldo.model_copy(update={"openrouter_presupuesto_s": 32.0})  # tras 30 s quedan 2 (< 5)
    assert _timeouts_por_intento(monkeypatch, ajustes, agotados=2) == [30.0]


# ---------------------------------------------------------------- esfuerzo de razonamiento

@respx.mock
def test_el_effort_configurado_va_en_el_body(settings: Settings) -> None:
    assert settings.openrouter_reasoning_effort == "minimal"  # medido en producción (tanda 2): ~3x más
    # rápido, igual acierto
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    extraer_campos(IMAGEN, settings)
    assert json.loads(ruta.calls[0].request.content)["reasoning"] == {"effort": "minimal"}


@respx.mock
def test_effort_vacio_no_envia_reasoning(settings: Settings) -> None:
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps(_contenido_modelo())))
    extraer_campos(IMAGEN, settings.model_copy(update={"openrouter_reasoning_effort": ""}))
    assert "reasoning" not in json.loads(ruta.calls[0].request.content)


@respx.mock
def test_el_respaldo_va_sin_effort(con_respaldo: Settings) -> None:
    # Otro proveedor puede no admitir «minimal»: el respaldo usa su razonamiento por defecto
    ruta = respx.post(URL).mock(side_effect=[httpx.Response(503), _respuesta(json.dumps(_contenido_modelo()))])
    extraer_campos(IMAGEN, con_respaldo)
    cuerpos = [json.loads(c.request.content) for c in ruta.calls]
    assert "reasoning" in cuerpos[0] and "reasoning" not in cuerpos[1] and cuerpos[1]["model"] == RESPALDO


@respx.mock
def test_la_lectura_de_terceros_no_lleva_effort(settings: Settings) -> None:
    from deca.extraccion import leer_deca_tercero
    ruta = respx.post(URL).mock(return_value=_respuesta(json.dumps({})))
    leer_deca_tercero("texto del DeCA", settings)
    assert "reasoning" not in json.loads(ruta.calls[0].request.content)


@respx.mock
def test_400_con_reasoning_se_repite_sin_el_con_el_mismo_modelo(
    settings: Settings, caplog: pytest.LogCaptureFixture,
) -> None:
    ruta = respx.post(URL).mock(side_effect=[httpx.Response(400, json={"error": {"message": "unsupported"}}),
                                             _respuesta(json.dumps(_contenido_modelo()))])
    with caplog.at_level("WARNING", logger="deca.extraccion"):
        r = extraer_campos(IMAGEN, settings)
    cuerpos = [json.loads(c.request.content) for c in ruta.calls]
    assert cuerpos[0]["reasoning"] == {"effort": "minimal"} and "reasoning" not in cuerpos[1]
    assert cuerpos[0]["model"] == cuerpos[1]["model"] == settings.openrouter_model
    assert r.error is None and r.modelo == settings.openrouter_model and r.peso_kg.valor == "24000"
    assert "OpenRouter rechazó reasoning.effort=minimal; leído sin él" in caplog.text


@pytest.mark.parametrize("estado", [401, 402, 403, 500])
@respx.mock
def test_solo_un_400_dispara_la_repeticion_sin_reasoning(settings: Settings, estado: int) -> None:
    ruta = respx.post(URL).mock(return_value=httpx.Response(estado))
    extraer_campos(IMAGEN, settings)  # sin respaldo configurado
    assert ruta.call_count == 1


@respx.mock
def test_si_sin_reasoning_tambien_da_400_no_hay_mas_intentos(con_respaldo: Settings) -> None:
    ruta = respx.post(URL).mock(return_value=httpx.Response(400))
    r = extraer_campos(IMAGEN, con_respaldo)
    assert ruta.call_count == 2 and r.error is not None  # con reasoning y sin él; un 400 no va al respaldo


def test_la_repeticion_sin_reasoning_respeta_el_plazo(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    ahora = [0.0]
    monkeypatch.setattr("deca.extraccion.openrouter._ahora", lambda: ahora[0])
    timeouts: list[float] = []

    class Cliente:
        def post(self, url: str, **kw: Any) -> httpx.Response:
            timeouts.append(kw["timeout"])
            if len(timeouts) == 1:
                ahora[0] += 70.0  # el 400 llega tarde
                return httpx.Response(400)
            return _respuesta(json.dumps(_contenido_modelo()))

    r = extraer_campos(IMAGEN, settings, client=Cliente(), plazo=80.0)  # type: ignore[arg-type]
    assert timeouts == [60.0, 10.0] and r.error is None  # la repetición solo con lo que queda del plazo


def test_peso_con_miles_de_cifras_es_no_leido() -> None:
    """``str(int)`` no admite más de 4300 cifras: el modelo puede devolver basura así y ``extraer_campos`` promete
    no lanzar nunca (la subida daba un 500)."""
    assert normalizar_peso("9" * 4400 + " kg") is None

"""Generación: PDF nativo con los datos del art. 6, metadatos, un único QR, publicación y hash."""

from __future__ import annotations

import hashlib
import io
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime

import pytest
from pypdf import PdfReader

from deca.config import Settings
from deca.models import Deca, DecaForm, EnvioForm, Usuario
from deca.services import decas, fichas, publicacion
from deca.services.pdf import fmt_peso
from deca.services.qr import qr_png
from deca.tiempo import parse_iso
from tests.conftest import DOMICILIO_TRANSPORTISTA, NIF_TRANSPORTISTA

FOTO_FALSA = b"\xff\xd8\xff\xe0JFIF-foto-del-albaran-que-nunca-debe-ir-al-pdf" * 50


def _texto(pdf: bytes) -> str:
    """Texto extraído con los espacios normalizados (las celdas de tabla parten líneas)."""
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


@pytest.fixture
def generado(deca_generado: Callable[..., Deca]) -> Deca:
    return deca_generado(autorizacion_especial="AEC-2026-0042", observaciones="Mercancía refrigerada a -18 ºC")


def _pdf(settings: Settings, d: Deca) -> bytes:
    assert d.ruta_pdf is not None
    return (settings.data_dir / d.ruta_pdf).read_bytes()


def test_estado_numero_y_ficheros(settings: Settings, generado: Deca) -> None:
    assert generado.estado == "generado" and generado.url_activa
    assert generado.numero == f"{generado.generado_en:%y}-00001" and generado.version == 1
    assert generado.ruta_pdf == f"pdf/{generado.numero}-v1.pdf"
    archivo = settings.data_dir / generado.ruta_pdf
    publico = publicacion.ruta_publica(settings, generado.uuid_url)
    assert archivo.read_bytes() == publico.read_bytes()
    assert publico.stat().st_mode & 0o777 == 0o644
    assert generado.generado_en is not None and generado.generado_en >= generado.creado_en
    assert generado.transportista_nif == NIF_TRANSPORTISTA


def test_hash_y_tamano(settings: Settings, generado: Deca) -> None:
    pdf = _pdf(settings, generado)
    assert generado.hash_pdf == hashlib.sha256(pdf).hexdigest()
    assert generado.tamano_pdf == len(pdf)
    assert len(pdf) < 300 * 1024  # típico < 300 KB; el límite legal es 5 MB


def test_texto_contiene_los_datos_del_art6(settings: Settings, generado: Deca, cargador) -> None:  # type: ignore[no-untyped-def]
    texto = _texto(_pdf(settings, generado))
    esperados = [
        "DOCUMENTO ELECTRÓNICO DE CONTROL ADMINISTRATIVO (DeCA)",
        "Cargador contractual", "Transportista efectivo",
        cargador.razon_social, cargador.nif, cargador.domicilio,          # a
        "Transportes Ejemplo S.L.", NIF_TRANSPORTISTA, DOMICILIO_TRANSPORTISTA,  # b
        "Puerto de Vigo, muelle de Guixar", "Polígono de A Granxa, O Porriño",  # c
        "Contenedor de pescado congelado", "24.500 kg",                    # d
        "AEC-2026-0042",                                                   # e
        "05/10/2026",                                                      # f
        "1234KLM", "R9876BCD",                                             # g
        "Mercancía refrigerada a -18 ºC",                                  # h
        generado.numero, f"https://deca.test/d/{generado.uuid_url}.pdf",
        "UTC",
    ]
    faltan = [e for e in esperados if e not in texto]
    assert not faltan, f"No aparecen en el PDF: {faltan}\n---\n{texto}"


def test_sin_autorizacion_ni_semirremolque_pone_no_aplica(
    conn: sqlite3.Connection, settings: Settings, deca_generado: Callable[..., Deca]
) -> None:
    rigido = fichas.crear_vehiculo(conn, matricula="0000AAA", tipo="rigido")
    d = deca_generado(matricula_tractora=rigido.matricula, matricula_semirremolque=None, autorizacion_especial=None)
    texto = _texto(_pdf(settings, d))
    assert "Semirremolque: No aplica" in texto
    assert "Autorización especial de circulación: No aplica" in texto


def test_tractora_de_la_flota_sin_semirremolque_no_genera(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm],
) -> None:
    """Art. 6 g): conjunto articulado = tractora y semirremolque. ``hacer_form`` usa una tractora de la flota."""
    b = decas.crear_borrador(conn, hacer_form(matricula_semirremolque=None), usuario_oficina, settings)
    with pytest.raises(decas.ValidacionError) as exc:
        decas.generar(conn, settings, b.id, usuario_oficina)
    assert any("semirremolque" in e for e in exc.value.errores)


def test_modificar_tampoco_quita_el_semirremolque_a_una_tractora(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    d = deca_generado()
    with pytest.raises(decas.ValidacionError):
        decas.modificar(conn, settings, d.id, hacer_form(matricula_semirremolque=None), "Sin remolque", usuario_oficina)


def test_vehiculo_fuera_de_la_flota_sin_semirremolque_genera(
    settings: Settings, deca_generado: Callable[..., Deca]
) -> None:
    d = deca_generado(matricula_tractora="0000AAB", matricula_semirremolque=None)
    assert "Semirremolque: No aplica" in _texto(_pdf(settings, d))


def test_metadatos(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm]
) -> None:
    """/CreationDate sale de ``creado_en`` de la fila (no de la hora de render) y /ModDate de ``modificado_en``."""
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    conn.execute("UPDATE decas SET creado_en = '2026-09-01T06:30:00Z' WHERE id = ?", (b.id,))
    d = decas.generar(conn, settings, b.id, usuario_oficina)
    meta = PdfReader(io.BytesIO(_pdf(settings, d))).metadata
    assert meta is not None
    assert meta.title == f"DeCA {d.numero} v1"
    assert meta.author == "Transportes Ejemplo S.L."
    assert meta["/CreationDate"] and meta["/ModDate"]
    assert meta.creation_date == parse_iso("2026-09-01T06:30:00Z") == d.creado_en
    assert meta.modification_date == d.modificado_en
    assert d.modificado_en > d.creado_en
    texto = _texto(_pdf(settings, d))
    assert "Creación: 01/09/2026 08:30 (06:30 UTC)" in texto  # hora de Madrid (CEST) con la UTC


def test_una_sola_imagen_el_qr_y_nunca_la_foto(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm]
) -> None:
    # Foto real en BD y en disco ligada al envío: aun así no debe acabar en el PDF.
    ruta = settings.fotos_dir / "2026" / "10" / "foto.jpg"
    ruta.parent.mkdir(parents=True)
    ruta.write_bytes(FOTO_FALSA)
    foto_id = conn.execute(
        "INSERT INTO fotos (ruta, sha256, subido_por, subido_en) VALUES (?, ?, ?, ?)",
        ("fotos/2026/10/foto.jpg", hashlib.sha256(FOTO_FALSA).hexdigest(), usuario_oficina.id, "2026-10-05T06:00:00Z"),
    ).lastrowid
    form = hacer_form(envios=[EnvioForm(origen="A", destino="B", naturaleza="C", peso_kg=10, foto_id=foto_id)])
    b = decas.crear_borrador(conn, form, usuario_oficina, settings)
    assert conn.execute("SELECT deca_id FROM fotos WHERE id = ?", (foto_id,)).fetchone()[0] == b.id
    d = decas.generar(conn, settings, b.id, usuario_oficina)
    pdf = _pdf(settings, d)
    pagina = PdfReader(io.BytesIO(pdf)).pages[0]
    assert len(pagina.images) == 1
    assert FOTO_FALSA[:64] not in pdf and b"foto-del-albaran" not in pdf


def test_qr_png_es_png_legible() -> None:
    from PIL import Image

    png = qr_png("https://deca.test/d/abc.pdf")
    assert png.startswith(b"\x89PNG")
    img = Image.open(io.BytesIO(png))
    assert img.width == img.height and img.width >= 200


def test_tildes_seleccionables(settings: Settings, generado: Deca) -> None:
    texto = _texto(_pdf(settings, generado))
    assert "Polígono" in texto and "Vehículos" in texto and "Envíos" in texto


def test_texto_con_caracteres_xml(settings: Settings, deca_generado: Callable[..., Deca]) -> None:
    d = deca_generado(observaciones="Frágil <no apilar> & mantener seco")
    assert "Frágil <no apilar> & mantener seco" in _texto(_pdf(settings, d))


def test_textos_larguisimos_no_rompen_la_generacion(
    settings: Settings, deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    # Un origen de miles de caracteres no cabe en una página del PDF (LayoutError): error claro, no un 500
    largo = EnvioForm(origen="Vigo " * 600, destino="Fontelo", naturaleza="Soja", peso_kg=1000,
                      numero_albaran="A" * (decas.MAX_TEXTO_ENVIO + 1))
    with pytest.raises(decas.ValidacionError) as e:
        deca_generado(envios=[largo])
    assert f"Envío 1: el origen supera los {decas.MAX_TEXTO_ENVIO} caracteres" in e.value.errores
    assert f"Envío 1: el nº de albarán supera los {decas.MAX_TEXTO_ENVIO} caracteres" in e.value.errores
    # En el límite sí se genera, y unas observaciones muy largas también
    al_limite = EnvioForm(origen="V" * decas.MAX_TEXTO_ENVIO, destino="D" * decas.MAX_TEXTO_ENVIO,
                          naturaleza="N" * decas.MAX_TEXTO_ENVIO, peso_kg=1000,
                          numero_albaran="A" * decas.MAX_TEXTO_ENVIO)
    assert deca_generado(envios=[al_limite] * 5).estado == "generado"
    assert deca_generado(observaciones="Frágil " * 1500).estado == "generado"


def test_fmt_peso() -> None:
    assert fmt_peso(24500) == "24.500"
    assert fmt_peso(1234.5) == "1.234,5"
    assert fmt_peso(7) == "7"
    # Con decimales que redondean a entero no queda la coma colgando («24.500, kg»)
    assert fmt_peso(24500.001) == "24.500" and fmt_peso(0.004) == "0" and fmt_peso(0.4) == "0,4"


def test_numeracion_correlativa_al_generar(deca_generado: Callable[..., Deca]) -> None:
    a, b = deca_generado(), deca_generado()
    assert int(b.numero[-5:]) == int(a.numero[-5:]) + 1


def test_fallo_del_pdf_no_deja_nada(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si falla tras archivar (p. ej. al publicar), ROLLBACK y ningún fichero queda escrito."""
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)

    def publicar_roto(*_a: object, **_k: object) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(publicacion, "publicar", publicar_roto)
    with pytest.raises(OSError):
        decas.generar(conn, settings, b.id, usuario_oficina)
    fila = conn.execute("SELECT estado, numero, ruta_pdf FROM decas WHERE id = ?", (b.id,)).fetchone()
    assert fila["estado"] == "borrador" and fila["ruta_pdf"] is None and fila["numero"].startswith("BORRADOR-")
    assert list(settings.pdf_dir.iterdir()) == [] and list(settings.public_dir.iterdir()) == []
    acciones = [r[0] for r in conn.execute("SELECT accion FROM auditoria WHERE deca_id = ?", (b.id,))]
    assert acciones == ["crear_borrador"]


def test_pdf_demasiado_grande(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    hacer_form: Callable[..., DecaForm], monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings)
    monkeypatch.setattr(decas, "TAMANO_MAX_PDF", 100)
    with pytest.raises(decas.DecaError, match="5 MB"):
        decas.generar(conn, settings, b.id, usuario_oficina)
    assert list(settings.pdf_dir.iterdir()) == []


def test_generado_en_iso_z(conn: sqlite3.Connection, generado: Deca) -> None:
    fila = conn.execute("SELECT creado_en, generado_en FROM decas WHERE id = ?", (generado.id,)).fetchone()
    assert fila["generado_en"].endswith("Z") and parse_iso(fila["generado_en"]) >= parse_iso(fila["creado_en"])


def test_pdf_huerfano_de_una_caida_no_bloquea_la_emision(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm],
) -> None:
    """El proceso murió tras escribir el archivo y antes del COMMIT: el número quedó libre y su
    fichero en disco. Se aparta (sin borrarlo) y el DeCA se genera."""
    from deca.services import publicacion
    from deca.services.numeracion import siguiente_numero
    from deca.tiempo import a_madrid, ahora_utc

    numero = siguiente_numero(conn, a_madrid(ahora_utc()).date())
    publicacion.archivar(settings, numero, 1, b"%PDF huerfano")
    d = decas.generar(conn, settings, decas.crear_borrador(conn, hacer_form(), usuario_oficina, settings).id,
                      usuario_oficina)
    assert d.numero == numero and d.estado == "generado"
    apartados = list(settings.pdf_dir.glob(f"{numero}-v1.huerfano-*.pdf"))
    assert len(apartados) == 1 and apartados[0].read_bytes() == b"%PDF huerfano"


def test_un_archivo_registrado_nunca_se_sobrescribe(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca],
) -> None:
    d = deca_generado()
    original = (settings.data_dir / (d.ruta_pdf or "")).read_bytes()
    conn.execute("UPDATE decas SET estado = 'borrador' WHERE id = ?", (d.id,))  # forzado: ya tiene número
    with pytest.raises(decas.DecaError, match="no se sobrescribe"):
        decas.generar(conn, settings, d.id, usuario_oficina)
    assert (settings.data_dir / (d.ruta_pdf or "")).read_bytes() == original


def _con_albaran(numero: str | None) -> list[EnvioForm]:
    return [EnvioForm(origen="Ribadal", destino="Fontelo", naturaleza="Salvado de trigo", peso_kg=18760,
                      numero_albaran=numero)]


def test_no_se_genera_otro_deca_con_un_albaran_ya_emitido(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    """Dos fotos del mismo albarán (hash distinto) llegaron a dar dos DeCA vivos. El número se compara sin
    mayúsculas ni espacios."""
    primero = deca_generado(envios=_con_albaran("GPZ/300748"))
    form = hacer_form(envios=_con_albaran("\tgpz /\u00a0300748 "))
    segundo = decas.crear_borrador(conn, form, usuario_oficina, settings)
    with pytest.raises(decas.ValidacionError) as e:
        decas.generar(conn, settings, segundo.id, usuario_oficina)
    assert primero.numero in e.value.errores[0] and "300748" in e.value.errores[0]
    assert decas.obtener(conn, segundo.id)[0].estado == "borrador"  # sigue editable: nada a medias


def test_albaran_de_un_deca_anulado_o_distinto_o_vacio_si_se_puede_generar(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    anulado = deca_generado(envios=_con_albaran("GPZ/1"))
    decas.anular(conn, settings, anulado.id, "Error", usuario_oficina)
    deca_generado(envios=_con_albaran("GPZ/1"))  # el anulado no cuenta: se puede volver a emitir
    deca_generado(envios=_con_albaran("GPZ/2"))
    deca_generado(envios=_con_albaran(None))
    deca_generado(envios=_con_albaran(None))  # sin nº de albarán no hay nada que comparar


def test_modificar_tampoco_deja_meter_un_albaran_de_otro_deca_vivo(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario,
    deca_generado: Callable[..., Deca], hacer_form: Callable[..., DecaForm],
) -> None:
    """Añadir un movimiento en ruta con «Modificar» es el camino más probable de duplicado; conservar el propio
    albarán en la versión nueva sí se puede."""
    a = deca_generado(envios=_con_albaran("GPZ/1"))
    b = deca_generado(envios=_con_albaran("GPZ/2"))
    with pytest.raises(decas.ValidacionError) as e:
        decas.modificar(conn, settings, b.id, hacer_form(envios=_con_albaran("gpz/1")), "Cambio", usuario_oficina)
    assert a.numero in e.value.errores[0]
    assert decas.obtener(conn, b.id)[0].estado == "generado"  # la versión anterior no se toca
    v2 = decas.modificar(conn, settings, a.id, hacer_form(envios=_con_albaran("GPZ/1"), observaciones="x"),
                         "Cambio", usuario_oficina)
    assert v2.version == 2


@pytest.mark.parametrize(("zona", "nota"), [
    ("Europe/Madrid", "Horas en horario peninsular (Europe/Madrid)."),
    ("Atlantic/Canary", "Horas en horario de Canarias (Atlantic/Canary)."),
])
def test_la_nota_de_horas_dice_la_zona_configurada(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm],
    zona: str, nota: str,
) -> None:
    s = settings.model_copy(update={"zona_horaria": zona})
    b = decas.crear_borrador(conn, hacer_form(), usuario_oficina, s)
    d = decas.generar(conn, s, b.id, usuario_oficina)
    assert nota in _texto(_pdf(s, d))


@pytest.mark.parametrize("peso", ["inf", "1e400"])
def test_peso_infinito_no_genera(deca_generado: Callable[..., Deca], peso: str) -> None:
    """«inf» (o un número que desborda a infinito) pasaba el «mayor que 0» y salía impreso en el PDF legal."""
    envio = EnvioForm(origen="Vigo", destino="O Porriño", naturaleza="Pescado congelado", peso_kg=peso)
    with pytest.raises(decas.ValidacionError, match="peso"):
        deca_generado(envios=[envio])


@pytest.mark.parametrize("origen", ["Constanța", "Łódź", "Vi\x00go", "Puerto 🚚"])
def test_texto_que_el_pdf_no_puede_imprimir_no_genera(deca_generado: Callable[..., Deca], origen: str) -> None:
    """La fuente del PDF (Helvetica, WinAnsi) pinta «■» en lo que no tiene: un dato del art. 6 dejaría de ser fiel."""
    envio = EnvioForm(origen=origen, destino="Vigo", naturaleza="Maíz", peso_kg=1000)
    with pytest.raises(decas.ValidacionError, match="no se puede escribir en el PDF"):
        deca_generado(envios=[envio])


def test_eñes_tildes_y_euro_si_se_imprimen(deca_generado: Callable[..., Deca]) -> None:
    envio = EnvioForm(origen="A Coruña, Àvila, Güeñes", destino="Vigo", naturaleza="Maíz (12 €/t)", peso_kg=1000)
    assert deca_generado(envios=[envio]).estado == "generado"


def test_fecha_de_transporte_muy_lejana_no_genera(
    deca_generado: Callable[..., Deca], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un 2062 por 2026: la URL pública no se retiraría nunca (la retención cuenta desde la fecha de transporte)."""
    monkeypatch.setattr(decas, "ahora_utc", lambda: datetime(2026, 12, 10, 10, tzinfo=UTC))
    with pytest.raises(decas.ValidacionError, match="más de 31 días"):
        deca_generado(fecha_transporte=date(2062, 12, 10))
    assert deca_generado(fecha_transporte=date(2027, 1, 10)).estado == "generado"  # justo en el margen


@pytest.mark.parametrize("peso", [1e308, 1_000_001])
def test_peso_absurdo_no_genera(deca_generado: Callable[..., Deca], peso: float) -> None:
    envio = EnvioForm(origen="Vigo", destino="Vigo", naturaleza="Maíz", peso_kg=peso)
    with pytest.raises(decas.ValidacionError, match=r"1\.000 t"):
        deca_generado(envios=[envio])


def test_conductor_tiene_que_tener_rol_de_conductor(
    conn: sqlite3.Connection, settings: Settings, usuario_oficina: Usuario, hacer_form: Callable[..., DecaForm],
    deca_generado: Callable[..., Deca],
) -> None:
    """La interfaz solo ofrece conductores, pero el servicio aceptaba a oficina por un POST a mano."""
    with pytest.raises(decas.ValidacionError, match="no es conductor"):
        decas.crear_borrador(conn, hacer_form(conductor_id=usuario_oficina.id), usuario_oficina, settings)
    d = deca_generado()
    with pytest.raises(decas.ValidacionError, match="no es conductor"):
        decas.modificar(conn, settings, d.id, hacer_form(conductor_id=usuario_oficina.id), "Cambio", usuario_oficina)
    with pytest.raises(decas.ValidacionError, match="no existe"):
        decas.modificar(conn, settings, d.id, hacer_form(conductor_id=9999), "Cambio", usuario_oficina)

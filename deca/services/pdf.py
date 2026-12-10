"""PDF nativo del DeCA con ReportLab (Resolución 2º).

Solo texto (Helvetica, seleccionable) y una imagen: el QR. La foto del albarán jamás entra aquí.
Los metadatos ``/CreationDate`` y ``/ModDate`` se fijan con pypdf a partir de los sellos de la fila,
porque ReportLab siempre escribe la hora del momento de render.
"""

from __future__ import annotations

import io
from datetime import datetime
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from deca.models import Cargador, Deca, Envio
from deca.tiempo import ZONA_POR_DEFECTO, a_utc, fmt_madrid, fmt_madrid_con_utc

QR_MM = 40  # ≥ 35 mm (requisito 2º.3)
MARGEN = 15 * mm
ANCHO_UTIL = A4[0] - 2 * MARGEN

_BASE = ParagraphStyle("base", fontName="Helvetica", fontSize=9.5, leading=12.5)
_TITULO = ParagraphStyle("titulo", parent=_BASE, fontName="Helvetica-Bold", fontSize=14, leading=18)
_SUB = ParagraphStyle("sub", parent=_BASE, fontName="Helvetica-Bold", fontSize=11, leading=15)
_ROTULO = ParagraphStyle("rotulo", parent=_BASE, fontName="Helvetica-Bold", fontSize=10.5, leading=14)
_PEQ = ParagraphStyle("peq", parent=_BASE, fontSize=8, leading=10)
_URL = ParagraphStyle("url", parent=_PEQ, alignment=TA_RIGHT)
_AVISO = ParagraphStyle("aviso", parent=_BASE, fontName="Helvetica-Bold", textColor=colors.HexColor("#8a1c1c"))
_CELDA = ParagraphStyle("celda", parent=_BASE, fontSize=9, leading=11.5)
_CELDA_CAB = ParagraphStyle("celda_cab", parent=_CELDA, fontName="Helvetica-Bold")


def _t(valor: object) -> str:
    """Escapa texto de usuario para los Paragraph de ReportLab (mini-XML)."""
    return escape("" if valor is None else str(valor))


def fmt_peso(peso: float) -> str:
    """Formato español: ``24500`` → ``24.500``; ``1234.5`` → ``1.234,5``."""
    texto = f"{peso:,.2f}".rstrip("0").rstrip(".")  # 24500.001 → «24.500», no «24.500,»
    return texto.replace(",", "_").replace(".", ",").replace("_", ".")


def cantidad(envio: Envio) -> str:
    """Peso o, sin peso, la magnitud alternativa: lo que sale en el PDF y en los avisos del bot."""
    if envio.peso_kg is not None and envio.peso_kg > 0:
        return f"{fmt_peso(envio.peso_kg)} kg"
    return envio.magnitud_alternativa or ""


def _fecha_pdf(dt: datetime) -> str:
    return a_utc(dt).strftime("D:%Y%m%d%H%M%S+00'00'")


def _caja(titulo: str, lineas: list[tuple[str, str | None]]) -> Table:
    filas = [[Paragraph(_t(titulo), _ROTULO)]]
    for etiqueta, valor in lineas:
        filas.append([Paragraph(f"<b>{_t(etiqueta)}:</b> {_t(valor or '')}", _BASE)])
    tabla = Table(filas, colWidths=[ANCHO_UTIL / 2 - 3 * mm])
    tabla.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return tabla


_ZONAS_CONOCIDAS = {"Europe/Madrid": "horario peninsular", "Atlantic/Canary": "horario de Canarias"}


def _nombre_zona(zona: str) -> str:
    """La nota de horas del PDF dice la zona en que están de verdad (``ZONA_HORARIA``), no siempre la peninsular."""
    nombre = _ZONAS_CONOCIDAS.get(zona)
    return f"{nombre} ({zona})" if nombre else f"la zona horaria {zona}"


def render_pdf(
    deca: Deca,
    envios: list[Envio],
    cargador: Cargador,
    url_publica: str,
    qr_png: bytes,
    creado_en: datetime,
    modificado_en: datetime,
    sustituye_a: Deca | None = None,
    zona: str = ZONA_POR_DEFECTO,
) -> bytes:
    """Compone el PDF A4 y devuelve sus bytes con metadatos de creación y modificación."""
    historia: list = []

    # Cabecera: título y sellos a la izquierda, QR a la derecha; URL en texto debajo.
    izquierda = [
        Paragraph("DOCUMENTO ELECTRÓNICO DE CONTROL ADMINISTRATIVO (DeCA)", _TITULO),
        Spacer(1, 2 * mm),
        Paragraph(f"Nº {_t(deca.numero)} · Versión {deca.version}", _SUB),
        Spacer(1, 2 * mm),
        Paragraph(f"<b>Creación:</b> {_t(fmt_madrid_con_utc(creado_en, zona))}", _BASE),
        Paragraph(f"<b>Última modificación:</b> {_t(fmt_madrid_con_utc(modificado_en, zona))}", _BASE),
        Paragraph(f"Horas en {_t(_nombre_zona(zona))}.", _PEQ),
    ]
    qr = Image(io.BytesIO(qr_png), width=QR_MM * mm, height=QR_MM * mm)
    cabecera = Table([[izquierda, qr]], colWidths=[ANCHO_UTIL - (QR_MM + 4) * mm, (QR_MM + 4) * mm])
    cabecera.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    historia += [cabecera, Paragraph(f"URL de descarga: {_t(url_publica)}", _URL), Spacer(1, 3 * mm)]

    if sustituye_a is not None:
        fecha_ant = fmt_madrid(sustituye_a.generado_en or sustituye_a.modificado_en, zona)
        historia += [
            Paragraph(
                f"Sustituye a la versión {sustituye_a.version} de {_t(fecha_ant)} · "
                f"Motivo: {_t(deca.motivo_cambio or '')}",
                _AVISO,
            ),
            Spacer(1, 3 * mm),
        ]

    # Art. 6 a) y b): cargador contractual y transportista efectivo, diferenciados.
    cajas = Table(
        [[
            _caja("Cargador contractual", [
                ("Razón social", cargador.razon_social),
                ("NIF", cargador.nif),
                ("Domicilio", cargador.domicilio),
            ]),
            _caja("Transportista efectivo", [
                ("Razón social", deca.transportista_razon_social),
                ("NIF", deca.transportista_nif),
                ("Domicilio", deca.transportista_domicilio),
            ]),
        ]],
        colWidths=[ANCHO_UTIL / 2, ANCHO_UTIL / 2],
    )
    cajas.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (0, 0), 3 * mm),
        ("RIGHTPADDING", (1, 0), (1, 0), 0),
    ]))
    historia += [cajas, Spacer(1, 4 * mm)]

    # Art. 6 f), g), e)
    historia += [
        Paragraph(
            f"<b>Fecha de realización del transporte:</b> {deca.fecha_transporte:%d/%m/%Y}", _BASE
        ),
        Spacer(1, 3 * mm),
        Paragraph("Vehículos", _ROTULO),
        Paragraph(f"<b>Tractora / vehículo:</b> {_t(deca.matricula_tractora)}", _BASE),
        Paragraph(f"<b>Semirremolque:</b> {_t(deca.matricula_semirremolque or 'No aplica')}", _BASE),
        Paragraph(
            f"<b>Autorización especial de circulación:</b> {_t(deca.autorizacion_especial or 'No aplica')}",
            _BASE,
        ),
        Spacer(1, 4 * mm),
    ]

    # Art. 6 c) y d): tabla de envíos (Resolución 6º: agrupación). Un DeCA por viaje con un movimiento
    # por albarán (carga fraccionada); el nº de albarán no es del art. 6 pero identifica cada línea.
    filas = [[Paragraph(t, _CELDA_CAB) for t in
              ("Nº", "Albarán", "Origen", "Destino", "Naturaleza", "Peso u otra magnitud")]]
    for i, e in enumerate(sorted(envios, key=lambda x: x.orden), start=1):
        filas.append([
            Paragraph(str(i), _CELDA),
            Paragraph(_t(e.numero_albaran or ""), _CELDA),
            Paragraph(_t(e.origen), _CELDA),
            Paragraph(_t(e.destino), _CELDA),
            Paragraph(_t(e.naturaleza), _CELDA),
            Paragraph(_t(cantidad(e)), _CELDA),
        ])
    anchos = [8 * mm, 30 * mm, 38 * mm, 38 * mm, 34 * mm]
    anchos.append(ANCHO_UTIL - sum(anchos))
    tabla = Table(filas, colWidths=anchos, repeatRows=1)
    tabla.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    historia += [Paragraph("Envíos", _ROTULO), Spacer(1, 1 * mm), tabla, Spacer(1, 4 * mm)]

    # Art. 6 h)
    historia += [
        Paragraph("Observaciones o reservas", _ROTULO),
        Paragraph(_t(deca.observaciones or "Ninguna").replace("\n", "<br/>"), _BASE),
        Spacer(1, 6 * mm),
        Paragraph(
            "Documento de control administrativo emitido conforme al art. 6 de la Orden FOM/2861/2012 "
            "y a la Resolución de la Dirección General de Transporte por Carretera y Ferrocarril "
            "de 5 de junio de 2026. Documento electrónico generado desde datos estructurados.",
            _PEQ,
        ),
    ]

    titulo = f"DeCA {deca.numero} v{deca.version}"
    autor = deca.transportista_razon_social  # /Author: el transportista efectivo que emite
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=MARGEN, rightMargin=MARGEN, topMargin=MARGEN, bottomMargin=MARGEN,
        title=titulo, author=autor, subject="Documento de control administrativo", creator="DeCA",
    )
    doc.build(historia)
    return _fijar_metadatos(buf.getvalue(), titulo, autor, creado_en, modificado_en)


def _fijar_metadatos(pdf: bytes, titulo: str, autor: str, creado_en: datetime, modificado_en: datetime) -> bytes:
    """Reescribe ``/CreationDate`` y ``/ModDate`` con las fechas reales de la fila."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    writer.add_metadata({
        "/Title": titulo,
        "/Author": autor,
        "/CreationDate": _fecha_pdf(creado_en),
        "/ModDate": _fecha_pdf(modificado_en),
    })
    salida = io.BytesIO()
    writer.write(salida)
    return salida.getvalue()

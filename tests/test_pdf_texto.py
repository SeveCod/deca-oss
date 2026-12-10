"""Lectura del texto de un PDF de tercero: tope de páginas y de tiempo (un PDF pequeño con cientos de páginas
caras de extraer no debe ocupar un núcleo minutos)."""

from __future__ import annotations

import io

import pytest
from reportlab.pdfgen import canvas

from deca.extraccion import pdf_texto


def _pdf(paginas: int) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for n in range(1, paginas + 1):
        c.drawString(72, 720, f"Pagina numero {n:03d}")
        c.showPage()
    c.save()
    return buf.getvalue()


def test_lee_solo_las_primeras_paginas() -> None:
    r = pdf_texto.texto_y_metadatos(_pdf(pdf_texto.MAX_PAGINAS_TEXTO + 5))
    assert r.legible
    assert f"Pagina numero {pdf_texto.MAX_PAGINAS_TEXTO:03d}" in r.texto
    assert f"Pagina numero {pdf_texto.MAX_PAGINAS_TEXTO + 1:03d}" not in r.texto


def test_deja_de_leer_al_vencer_el_plazo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_texto, "PLAZO_TEXTO_S", -1.0)  # vencido desde el principio
    r = pdf_texto.texto_y_metadatos(_pdf(3))
    assert r.legible and "Pagina numero" not in r.texto


def test_un_deca_corto_se_lee_entero() -> None:
    r = pdf_texto.texto_y_metadatos(_pdf(2))
    assert "Pagina numero 001" in r.texto and "Pagina numero 002" in r.texto

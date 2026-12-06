"""Comprobaciones deterministas de un DeCA de tercero. El modelo solo lee; aquí se decide.

Cada comprobación sale ``ok``, ``aviso`` o ``error`` con un texto corto; el estado del DeCA es el peor.
Recordatorio legal en los textos: aunque lo emita el consignatario, los datos e, f y g del art. 6 son
responsabilidad del transportista efectivo (art. 7.3 de la Orden FOM/2861/2012).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from deca.extraccion import LecturaTercero
from deca.extraccion.pdf_texto import TextoPdf
from deca.models import Comprobacion, normalizar_matricula, normalizar_nif
from deca.tiempo import fecha_leida

Resultado = Literal["ok", "aviso", "error"]
MAX_BYTES_RESOLUCION = 5 * 1024 * 1024  # Resolución 2º.1
_ORDEN: dict[str, int] = {"ok": 0, "aviso": 1, "error": 2}
_ART_7_3 = " (responsabilidad del transportista efectivo, art. 7.3)"


def peor(comprobaciones: list[Comprobacion]) -> Resultado:
    return max((c.resultado for c in comprobaciones), key=_ORDEN.__getitem__, default="ok")


def _dato(clave: str, presente: bool, etiqueta: str, extra: str = "") -> Comprobacion:
    if presente:
        return Comprobacion(clave=clave, resultado="ok", texto=f"Art. 6 {etiqueta}: presente")
    return Comprobacion(clave=clave, resultado="error", texto=f"Falta el dato {etiqueta} del art. 6{extra}")


def _datos_art6(lectura: LecturaTercero) -> list[Comprobacion]:
    envios = lectura.envios
    return [
        _dato("art6_a", all((lectura.cargador_nombre, lectura.cargador_nif, lectura.cargador_domicilio)),
              "a) (cargador contractual: nombre, NIF y domicilio)"),
        _dato("art6_b", all((lectura.transportista_nombre, lectura.transportista_nif)),
              "b) (transportista efectivo: nombre y NIF)"),
        _dato("art6_c", bool(envios) and all(e.get("origen") and e.get("destino") for e in envios),
              "c) (origen y destino de cada envío)"),
        _dato("art6_d", bool(envios) and all(e.get("naturaleza") and e.get("peso_o_magnitud") for e in envios),
              "d) (naturaleza y peso o magnitud de la mercancía)"),
        Comprobacion(clave="art6_e", resultado="ok",
                     texto="Art. 6 e) (autorización especial): " + ("presente" if lectura.autorizacion_especial
                                                                    else "no aplica")),
        _dato("art6_f", bool(lectura.fecha_transporte), "f) (fecha del transporte)", _ART_7_3),
        _dato("art6_g", bool(lectura.matricula_tractora), "g) (matrícula del vehículo)", _ART_7_3),
    ]


def validar(
    lectura: LecturaTercero,
    pdf: TextoPdf,
    *,
    tamano: int,
    nif_empresa: str | None,
    matriculas_flota: set[str],
    matricula_habitual: str | None,
    hoy: date,
    duplicado_de: int | None = None,
    redirecciones: list[str] | None = None,
) -> list[Comprobacion]:
    """Lista de comprobaciones. ``nif_empresa`` None = falta en la configuración; ``matriculas_flota``
    normalizadas; ``matricula_habitual`` la del vehículo habitual de quien lo importa (si tiene)."""
    c: list[Comprobacion] = []
    if not pdf.legible:
        return [Comprobacion(clave="pdf", resultado="error", texto="El PDF no se puede abrir: está dañado.")]
    if not pdf.texto:
        c.append(Comprobacion(clave="texto", resultado="aviso",
                              texto="Posible PDF escaneado, no nativo (Resolución 2º.2): no tiene texto."))
    if lectura.error:
        c.append(Comprobacion(clave="lectura", resultado="error",
                              texto=f"No se pudieron leer los datos del PDF ({lectura.error}): revísalo a mano."))
    else:
        c += _datos_art6(lectura)
        # Lo que dice el modelo se coteja con el texto: un dato que no está en el PDF (alucinado o
        # dictado por un texto inyectado) nunca da «ok».
        texto = normalizar_nif(pdf.texto)

        nif = normalizar_nif(lectura.transportista_nif)
        if nif and nif not in texto:
            c.append(Comprobacion(clave="nif_transportista", resultado="error",
                                  texto=f"El NIF {lectura.transportista_nif} no aparece en el texto del PDF: "
                                        "revísalo a mano."))
        elif nif and nif_empresa is None:
            c.append(Comprobacion(clave="nif_transportista", resultado="aviso",
                                  texto="No se puede comprobar el NIF del transportista: falta EMPRESA_NIF."))
        elif nif:
            ok = nif == normalizar_nif(nif_empresa)
            c.append(Comprobacion(
                clave="nif_transportista", resultado="ok" if ok else "error",
                texto="El transportista efectivo es la empresa" if ok else
                f"El NIF del transportista efectivo ({lectura.transportista_nif}) no es el de la empresa "
                "(EMPRESA_NIF).",
            ))

        for clave, valor in (("matricula_tractora", lectura.matricula_tractora),
                             ("matricula_semirremolque", lectura.matricula_semirremolque)):
            m = normalizar_matricula(valor)
            if not m:
                continue
            if m not in texto:
                c.append(Comprobacion(clave=clave, resultado="error",
                                      texto=f"La matrícula {valor} no aparece en el texto del PDF: revísalo a mano."))
            elif m not in matriculas_flota:
                c.append(Comprobacion(clave=clave, resultado="error",
                                      texto=f"La matrícula {valor} no es de la flota" + _ART_7_3 + "."))
            elif clave == "matricula_tractora" and matricula_habitual and m != matricula_habitual:
                c.append(Comprobacion(clave=clave, resultado="aviso",
                                      texto=f"La tractora {valor} no es el vehículo habitual del conductor "
                                            f"({matricula_habitual})."))
            else:
                c.append(Comprobacion(clave=clave, resultado="ok", texto=f"Matrícula {valor} de la flota"))

        if lectura.fecha_transporte:
            fecha = fecha_leida(lectura.fecha_transporte)
            if fecha is None:
                c.append(Comprobacion(clave="fecha", resultado="aviso",
                                      texto=f"Fecha del transporte no reconocida: {lectura.fecha_transporte}."))
            elif fecha != hoy:
                c.append(Comprobacion(clave="fecha", resultado="aviso",
                                      texto=f"La fecha del transporte ({fecha:%d/%m/%Y}) no es hoy."))

    if not pdf.creation_date:
        c.append(Comprobacion(clave="metadatos", resultado="aviso",
                              texto="El PDF no lleva fecha de creación en sus metadatos."))
    if tamano > MAX_BYTES_RESOLUCION:
        c.append(Comprobacion(clave="tamano", resultado="aviso",
                              texto="El PDF pasa de 5 MB (Resolución 2º.1)."))
    if duplicado_de is not None:
        c.append(Comprobacion(clave="duplicado", resultado="aviso",
                              texto=f"Mismo PDF que el DeCA de tercero #{duplicado_de} con otra URL: "
                                    "posible duplicado."))
    if redirecciones:
        c.append(Comprobacion(clave="redirecciones", resultado="ok",
                              texto="La URL redirigió a: " + " → ".join(redirecciones)))
    return c

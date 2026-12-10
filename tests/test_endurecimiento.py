"""El endurecimiento de los ficheros de despliegue no se pierde en silencio: todo servicio de Docker Compose sin
escalada de privilegios ni capacidades, y la unidad systemd con su sandbox y usuario sin privilegios."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).parent.parent
SERVICIOS = yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


@pytest.mark.parametrize("nombre", sorted(SERVICIOS))
def test_servicios_compose_sin_privilegios(nombre: str) -> None:
    servicio = SERVICIOS[nombre]
    assert "no-new-privileges:true" in (servicio.get("security_opt") or [])
    assert (servicio.get("cap_drop") or []) == ["ALL"]
    assert all(p.startswith("127.0.0.1:") for p in servicio.get("ports") or [])


def test_unidad_systemd_endurecida() -> None:
    unidad = (RAIZ / "deploy" / "deca.service").read_text(encoding="utf-8")
    directivas = dict(re.findall(r"^(\w+)=(.*)$", unidad, re.MULTILINE))
    esperadas = {
        "User": "deca",
        "UMask": "0027",
        "NoNewPrivileges": "true",
        "PrivateTmp": "true",
        "ProtectSystem": "full",
        "ProtectHome": "true",
        "ProtectKernelTunables": "true",
        "ProtectControlGroups": "true",
        "RestrictSUIDSGID": "true",
    }
    assert {k: directivas.get(k) for k in esperadas} == esperadas


def test_la_imagen_lleva_la_licencia_y_los_avisos() -> None:
    """La imagen distribuye el código (AGPL-3.0) y ``static/lib/jsQR.js`` (Apache-2.0 §4): las dos licencias piden
    entregar su texto con la copia."""
    copias = re.findall(r"^COPY\s+(.+)$", (RAIZ / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
    copiado = " ".join(copias).split()
    assert {"LICENSE", "NOTICE", "LICENSES"} <= set(copiado), copias
    ignorado = (RAIZ / ".dockerignore").read_text(encoding="utf-8").split()
    assert not {"LICENSE", "NOTICE", "LICENSES", "LICENSES/"} & set(ignorado)

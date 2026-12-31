"""Lo que README, SECURITY e INSTALL prometen de los ficheros de despliegue de ejemplo (nginx, bucle de tareas de
Docker Compose, cron, logrotate y ``serve``): si alguien los cambia, el test lo dice."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from deca import __main__ as cli

RAIZ = Path(__file__).parent.parent
NGINX = (RAIZ / "deploy" / "nginx-deca.conf").read_text(encoding="utf-8")


def _location(prefijo: str) -> str:
    """Cuerpo del bloque ``location <prefijo> { … }`` del vhost (sin bloques anidados)."""
    m = re.search(r"location\s+" + re.escape(prefijo) + r"\s*\{(.*?)\n    \}", NGINX, re.DOTALL)
    assert m, f"falta location {prefijo}"
    return m.group(1)


def test_nginx_solo_tls_moderno_y_hsts() -> None:
    assert re.search(r"^\s*ssl_protocols\s+TLSv1\.2\s+TLSv1\.3;", NGINX, re.MULTILINE)
    assert "Strict-Transport-Security" in NGINX


def test_nginx_frena_el_login_por_ip() -> None:
    assert "limit_req zone=deca_login" in _location("= /login")


def test_nginx_no_expone_la_api_de_viajes() -> None:
    assert "return 404;" in _location("^~ /api/viajes")


@pytest.mark.parametrize("prefijo", ["^~ /c/", "^~ /telegram/webhook/"])
def test_nginx_no_registra_las_rutas_con_secreto(prefijo: str) -> None:
    assert "access_log off;" in _location(prefijo)


def test_nginx_error_log_solo_lo_critico() -> None:
    """Cada línea del error_log lleva la petición con su query (la matrícula del filtro): solo ``crit``."""
    texto = (RAIZ / "deploy" / "nginx-deca.conf").read_text("utf-8")
    niveles = re.findall(r"^\s*error_log\s+\S+(?:\s+(\w+))?;", texto, re.MULTILINE)
    assert niveles and all(n == "crit" for n in niveles)


def test_nginx_registra_sin_query_ni_referer() -> None:
    """La matrícula del filtro del listado va en la query: el log de accesos de nginx no la guarda."""
    texto = (RAIZ / "deploy" / "nginx-deca.conf").read_text("utf-8")
    formato = re.search(r"log_format deca_sin_consulta (.*?);", texto, re.DOTALL).group(1)  # type: ignore[union-attr]
    assert "$uri" in formato and "$request " not in formato and "$request_uri" not in formato
    assert "$http_referer" not in formato and "$args" not in formato and "$query_string" not in formato
    assert "access_log /var/log/nginx/access.log deca_sin_consulta;" in texto


def test_nginx_sirve_los_pdf_publicos_aislados() -> None:
    cuerpo = _location("^~ /d/")
    assert "default-src 'none'; sandbox" in cuerpo and "alias" in cuerpo
    assert "autoindex off" in cuerpo and "default_type application/pdf" in cuerpo
    assert 'Cache-Control "no-store"' in cuerpo
    assert 'X-Robots-Tag "noindex, nofollow"' in cuerpo  # como la app: el PDF lleva NIF y direcciones


def test_nginx_limites_de_peticiones_cuerpo_y_espera() -> None:
    """INSTALL: zonas general y de API (además de la del login), subidas de 25 MB y 90 s para leer fotos."""
    assert "zone=deca_general" in _location("/") and "zone=deca_api" in NGINX
    assert re.search(r"^\s*client_max_body_size 25m;", NGINX, re.MULTILINE)
    assert re.search(r"proxy_read_timeout 90s;", NGINX)


def test_bucle_de_tareas_de_compose() -> None:
    """Cola cada minuto, vigilancia cada 5 y tarea diaria y copia una vez al día a partir de las 03:00 UTC."""
    guion = "".join(yaml.safe_load((RAIZ / "docker-compose.yml").read_text("utf-8"))["services"]["tareas"]["command"])
    assert "sleep 60" in guion and "python -m deca telegram-cola" in guion
    assert re.search(r"n % 5\)\) -eq 0 \]; then python -m deca vigilar", guion)
    assert 'date -u +%H)" -ge 3' in guion
    assert "python -m deca tarea-diaria" in guion and "python -m deca backup --destino /backups" in guion


def test_cron_de_ejemplo_lanza_las_cuatro_tareas() -> None:
    lineas = [x for x in (RAIZ / "deploy" / "deca.cron").read_text("utf-8").splitlines() if re.match(r"^[\d*]", x)]
    comandos = {re.search(r"-m deca ([a-z-]+)", x).group(1): x.split()[:5] for x in lineas}  # type: ignore[union-attr]
    assert comandos["telegram-cola"] == ["*"] * 5
    assert comandos["vigilar"][0] == "*/5"
    assert comandos["tarea-diaria"][1] == comandos["backup"][1] == "3"
    logs = {c: re.search(r">> /opt/deca/logs/([a-z-]+\.log) 2>&1$", x).group(1)  # type: ignore[union-attr]
            for c, x in ((re.search(r"-m deca ([a-z-]+)", x).group(1), x) for x in lineas)}  # type: ignore[union-attr]
    assert logs["tarea-diaria"] == "tareas.log" and logs["backup"] == "backup.log"
    assert logs["vigilar"] == "vigilar.log"
    # La redirección crea el log con la umask de cron (022): legible por todos sin esto
    assert all(" deca umask 027 && cd /opt/deca && " in x for x in lineas)


def test_logrotate_de_ejemplo_rota_los_logs_del_cron() -> None:
    texto = (RAIZ / "deploy" / "deca.logrotate").read_text("utf-8")
    assert "/opt/deca/logs/*.log" in texto and "copytruncate" in texto
    assert re.search(r"^\s*weekly$", texto, re.MULTILINE)


def test_imagen_docker_sin_root_con_healthcheck_y_migracion() -> None:
    """INSTALL: la app corre como ``deca``, se vigila con /healthz, migra al arrancar y lee /data/deca.env."""
    texto = (RAIZ / "Dockerfile").read_text("utf-8")
    assert re.search(r"^USER deca$", texto, re.MULTILINE)
    assert "HEALTHCHECK" in texto and "/healthz" in texto
    assert "python -m deca migrate && exec python -m deca serve" in texto
    assert "DECA_CONFIG=/data/deca.env" in texto


def test_serve_escucha_solo_en_local_por_defecto(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    llamadas: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: llamadas.append(kw))
    assert cli.main(["serve"]) == 0
    assert llamadas[0]["host"] == "127.0.0.1" and llamadas[0]["port"] == 8010


def test_serve_pasa_forwarded_allow_ips_a_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    llamadas: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: llamadas.append(kw))
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.18.0.1")
    assert cli.main(["serve"]) == 0
    assert llamadas[0]["forwarded_allow_ips"] == "172.18.0.1" and llamadas[0]["proxy_headers"] is True


def test_la_unidad_systemd_arranca_por_la_cli() -> None:
    """Por ``python -m deca serve``: una configuración mala da una línea en el journal (no el traceback de pydantic)
    y ``FORWARDED_ALLOW_IPS`` sale del .env, como con Docker."""
    texto = (RAIZ / "deploy" / "deca.service").read_text("utf-8")
    assert re.search(r"^ExecStart=/opt/deca/\.venv/bin/python -m deca serve --host 127\.0\.0\.1 --port 8010$", texto,
                     re.MULTILINE)


CONFIG_SYSTEMD = "DECA_CONFIG=/opt/deca/data/deca.env"


def test_servicio_cron_y_deploy_leen_la_misma_configuracion_en_data() -> None:
    """El código es de root y la app no puede escribir fuera de data/ y logs/: la configuración vive en data/."""
    servicio = (RAIZ / "deploy" / "deca.service").read_text("utf-8")
    cron = (RAIZ / "deploy" / "deca.cron").read_text("utf-8")
    deploy = (RAIZ / "deploy" / "deploy.sh").read_text("utf-8")
    assert f"Environment={CONFIG_SYSTEMD}" in servicio and "EnvironmentFile" not in servicio
    assert re.search(rf"^{CONFIG_SYSTEMD}$", cron, re.MULTILINE)
    assert 'CONFIG="${DECA_CONFIG:-$APP/data/deca.env}"' in deploy and 'DECA_CONFIG="$CONFIG"' in deploy


def test_deploy_ejecuta_git_y_pip_como_el_dueno_del_codigo() -> None:
    """Como root si el código es de root (la app no puede reescribir lo que root ejecuta); git, además, se niega
    a trabajar en un repo de otro usuario."""
    deploy = (RAIZ / "deploy" / "deploy.sh").read_text("utf-8")
    assert 'DUENO=$(ls -ld "$APP/.git"' in deploy
    assert not re.search(r'sudo -u "\$USUARIO" (git|"\$VENV/bin/pip")', deploy)
    assert 'como_dueno git -C "$APP" pull --ff-only' in deploy and 'como_dueno "$VENV/bin/pip" install' in deploy


def test_imagen_base_por_digest_y_dependencias_con_hashes() -> None:
    """Cadena de suministro: la misma imagen base y los mismos paquetes que se probaron (dependabot actualiza ambos)."""
    docker = (RAIZ / "Dockerfile").read_text("utf-8")
    assert re.search(r"^FROM python:3\.12-slim@sha256:[0-9a-f]{64}$", docker, re.MULTILINE)
    lineas = [x for x in (RAIZ / "requirements.txt").read_text("utf-8").splitlines() if x and x[0].isalnum()]
    assert lineas and all("==" in x and x.endswith("\\") for x in lineas)  # cada paquete fijado y seguido de hashes

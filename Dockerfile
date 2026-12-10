# Imagen de DeCA: FastAPI + uvicorn, datos en el volumen /data.
# La configuración que escribe `python -m deca configurar` vive en el volumen (/data/deca.env).
# Construir:  docker build -t deca .
# Uso con compose: ver docker-compose.yml y docs/INSTALL.md.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    DECA_CONFIG=/data/deca.env

WORKDIR /app

# Dependencias primero (capa cacheable). requirements.txt se genera con
# `uv export --no-dev --no-emit-project -o requirements.txt`.
COPY requirements.txt ./
RUN pip install -r requirements.txt

# openssl (CLI) solo hace falta para `python -m deca backup-externo` (copia cifrada con openssl cms)
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssl \
    && rm -rf /var/lib/apt/lists/*

# Usuario sin privilegios y carpeta de datos suya antes de declarar el volumen
RUN groupadd --system deca \
    && useradd --system --gid deca --home-dir /app --shell /usr/sbin/nologin deca \
    && mkdir -p /data /backups \
    && chown deca:deca /data /backups \
    && chmod 750 /data /backups

COPY deca ./deca
COPY LICENSE NOTICE ./
COPY LICENSES ./LICENSES

USER deca
VOLUME ["/data", "/backups"]
EXPOSE 8010

# Sin curl en la imagen slim: el healthcheck usa Python
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8010/healthz', timeout=4).status == 200 else 1)"]

# migrate es idempotente: crea o actualiza el esquema en cada arranque
# umask 027: la BD, las fotos y los PDF archivados no quedan legibles para otros usuarios del host (bind mount)
CMD ["sh", "-c", "umask 027 && python -m deca migrate && exec python -m deca serve --host 0.0.0.0 --port 8010"]

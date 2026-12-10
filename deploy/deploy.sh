#!/usr/bin/env bash
# Actualiza una instalación de DeCA con systemd (docs/INSTALL.md). Se ejecuta como root en el servidor:
#   sudo bash /opt/deca/deploy/deploy.sh
#
# Pasos: copia de la BD (con el código aún instalado) → git pull --ff-only → dependencias → migraciones →
# reinicio → /healthz. Si algo falla después del pull, imprime cómo volver a la versión anterior.
# El servidor solo consume git: si hay commits locales o divergencia, se para sin desplegar.
# No toca nginx, cron ni systemd: si cambian los ficheros de deploy/, cópialos a mano.
set -Eeuo pipefail  # -E: la trampa ERR también salta dentro de funciones (como_app)

APP="${DECA_APP_DIR:-/opt/deca}"
USUARIO="${DECA_USER:-deca}"
BACKUPS="${DECA_BACKUP_DIR:-/opt/backups/deca}"
PUERTO="${DECA_PORT:-8010}"
VENV="$APP/.venv"
CONFIG="${DECA_CONFIG:-$APP/data/deca.env}"  # la de deploy/deca.service y deploy/deca.cron

if [[ $EUID -ne 0 ]]; then
    echo "deploy.sh debe ejecutarse como root" >&2
    exit 1
fi

# La app corre como $USUARIO con la configuración del servicio (y el .env del directorio de trabajo, si queda)
como_app() { sudo -u "$USUARIO" env DECA_CONFIG="$CONFIG" bash -c "cd '$APP' && $1"; }

# git y pip, como el dueño del código: root en una instalación que sigue docs/INSTALL.md (el usuario de la app no
# puede reescribir lo que este guion ejecuta como root); $USUARIO en las anteriores, hasta que se pasen a root.
DUENO=$(ls -ld "$APP/.git" | awk '{print $3}')  # portátil: el stat de GNU y el de BSD difieren
como_dueno() { sudo -u "$DUENO" "$@"; }
if [[ "$DUENO" != root ]]; then
    echo "[deploy] AVISO: el código es de $DUENO, que puede modificar este guion (se ejecuta como root)." >&2
    echo "[deploy] Pásalo a root como dice docs/INSTALL.md («Actualizar desde una instalación anterior»)." >&2
fi

# Antes de tocar el código: si la copia falla, no ha cambiado nada. La ruta de la BD sale de la configuración
# (DATA_DIR puede no ser $APP/data), absoluta: el guion puede lanzarse desde cualquier directorio
echo "[deploy] copia de la BD"
BD=$(como_app "'$VENV/bin/python' -c 'from deca.config import Settings; print(Settings().db_path.resolve())'")
if [[ -f "$BD" ]]; then
    install -d -o "$USUARIO" -g "$USUARIO" -m 700 "$BACKUPS"
    como_app "'$VENV/bin/python' -m deca backup --destino '$BACKUPS'" \
        || { echo "la copia previa falló: no se ha desplegado nada" >&2; exit 1; }
else
    echo "[deploy] no hay BD en $BD (instalación nueva): sin copia"
fi

PREVIO=$(como_dueno git -C "$APP" rev-parse HEAD)
echo "[deploy] git pull --ff-only"
if ! como_dueno git -C "$APP" pull --ff-only --quiet; then
    echo "git pull --ff-only falló (divergencia o cambios locales): resolver a mano, no se ha desplegado nada" >&2
    exit 1
fi

volver_atras() {
    echo "[deploy] FALLÓ tras actualizar el código (antes: ${PREVIO:0:12}). Para volver a la versión anterior:" >&2
    echo "  sudo -u $DUENO git -C $APP reset --hard $PREVIO" >&2
    echo "  sudo -u $DUENO $VENV/bin/pip install -q -r $APP/requirements.txt" >&2
    echo "  si ya migró, restaura la copia más reciente de $BACKUPS sobre $BD con el servicio parado" >&2
    echo "  systemctl restart deca" >&2
}
trap volver_atras ERR

echo "[deploy] dependencias"
como_dueno "$VENV/bin/pip" install -q -r "$APP/requirements.txt"
# Precompilado por el dueño: si el código es de root, la app (sin permiso de escritura) no deja .pyc y cada cron
# por minuto volvería a compilar al importar
como_dueno "$VENV/bin/python" -m compileall -q "$APP/deca"

echo "[deploy] migraciones"
como_app "'$VENV/bin/python' -m deca migrate"

echo "[deploy] reinicio del servicio"
systemctl restart deca

echo "[deploy] esperando /healthz"
ok=0
for _ in $(seq 1 15); do
    if curl -fsS "http://127.0.0.1:$PUERTO/healthz" >/dev/null 2>&1; then
        ok=1
        break
    fi
    sleep 1
done
if [[ $ok -ne 1 ]]; then
    echo "/healthz no responde tras 15 s: revisar 'journalctl -u deca -n 50'" >&2
    volver_atras
    exit 1
fi
trap - ERR
curl -fsS "http://127.0.0.1:$PUERTO/healthz"
echo
echo "[deploy] OK, desplegado $(como_dueno git -C "$APP" rev-parse --short HEAD)"
echo "[deploy] si usas el bot de Telegram: cd $APP && sudo -u $USUARIO env DECA_CONFIG=$CONFIG .venv/bin/python -m deca" \
     "telegram-webhook"

# Instalación

Dos formas de instalar DeCA en un servidor propio:

- **[Docker Compose](#docker-compose)**: la más rápida. La app y sus tareas periódicas en contenedores.
- **[systemd + nginx](#systemd--nginx)**: la app en un entorno virtual de Python, nginx delante y cron.

En las dos hace falta:

- Un servidor Linux con un dominio propio (en los ejemplos, `deca.example.com`) apuntando a él.
- **HTTPS con TLS 1.2 o superior** (lo exige la Resolución). El certificado es a tu elección; los ejemplos
  usan Let's Encrypt con `certbot`.
- Un proxy inverso delante de la app. La app escucha en `127.0.0.1:8010` y **no debe exponerse directa**:
  el login por PIN solo se frena en la app (sin bloqueo) y el límite de peticiones por IP lo pone el proxy
  ([SECURITY.md](../SECURITY.md)). El proxy debe limitar también el tamaño del cuerpo de las peticiones
  (nginx: `client_max_body_size 25m`, ya en la plantilla; Caddy: `request_body { max_size 25MB }`; Traefik:
  middleware `buffering` con `maxRequestBodyBytes`). La app también rechaza (413) lo que pase de 25 MB, pero el
  proxy lo corta antes de que ocupe una conexión con la app.
- Opcional: una clave de [OpenRouter](https://openrouter.ai) para leer las fotos y un bot de Telegram.

Recursos: la app es un único proceso Python con SQLite; un servidor pequeño (1–2 GB de RAM) basta.

La URL pública de cada DeCA (`https://deca.example.com/d/<uuid>.pdf`) tiene que abrir **siempre** que haya un
camión en ruta: vigílala con un monitor externo (por ejemplo, una comprobación HTTP de `/healthz` cada
5 minutos), vigila también la caducidad del certificado y configura el latido de las tareas
([Monitor y alertas](#monitor-y-alertas)).

## Docker Compose

```bash
git clone <url-de-este-repositorio> /opt/deca && cd /opt/deca
docker compose up -d --build                        # requiere docker compose 2.24 o posterior
docker compose ps                                   # app: healthy
docker compose exec app python -m deca configurar   # asistente
docker compose restart
curl -fsS http://127.0.0.1:8010/healthz
```

El asistente (`python -m deca configurar`) pide los datos del transportista (`EMPRESA_RAZON_SOCIAL`,
`EMPRESA_NIF` con su dígito de control, `EMPRESA_DOMICILIO`), `BASE_URL=https://deca.example.com`,
`APP_NOMBRE`, y opcionalmente `OPENROUTER_API_KEY` y el bot de Telegram (genera el secreto del webhook), y crea
el primer usuario de oficina. Escribe en el volumen (`DECA_CONFIG=/data/deca.env`, permisos 600), así que la
configuración sobrevive a reconstruir la imagen. Sin `--forzar` no cambia valores ya configurados; las líneas
que no gestiona (p. ej. `ALBARAN_DECA_PAPEL_REGEX`) se conservan tal cual. `SECRET_KEY` no hace falta: la app
genera `/data/secret_key`. Detalle de todas las variables: [CONFIGURACION.md](CONFIGURACION.md).

Sin terminal (scripts, CI) el asistente toma los datos de opciones y los secretos del entorno:

```bash
docker compose exec -T -e DECA_PIN_OFICINA -e OPENROUTER_API_KEY app python -m deca configurar \
  --razon-social "Transportes Ejemplo S.L." --nif B00000000 --domicilio "Calle Ejemplo 1, Vigo" \
  --base-url https://deca.example.com
```

También puedes gestionar la configuración fuera del contenedor con un fichero de entorno junto a
`docker-compose.yml` (o en otra ruta con `DECA_ENV_FILE=/ruta`): es opcional y **gana** a lo que escriba el
asistente (el asistente avisa si una variable del entorno pisa lo que acaba de escribir).

Qué arranca:

- `app`: migra el esquema y arranca uvicorn. Publica `127.0.0.1:8010` en el host. Usuario sin privilegios
  dentro del contenedor y healthcheck a `/healthz`.
- `tareas`: un bucle que cada minuto envía la cola de Telegram, cada 5 minutos ejecuta `vigilar` y, una
  vez al día a partir de las 03:00 UTC, la `tarea-diaria` (entrega automática, retirada de URL, purga),
  una copia de la BD en el volumen `deca-backups` (rota las de más de 30 días) y, con
  `BACKUP_EXTERNO_CERTIFICADO`, la copia completa cifrada en `deca-backups/externo` ([Copias](#copias)).
- Volúmenes: `deca-data` (`/data`: BD, PDF, fotos) y `deca-backups` (`/backups`; lo montan `app` y `tareas`).

Delante, el proxy con HTTPS. Con nginx en el host, usa [`deploy/nginx-deca.conf`](../deploy/nginx-deca.conf)
tal cual salvo `/d/`: ese bloque sirve los PDF desde disco con `alias` y el volumen de Docker no está en
`/opt/deca/data/public`. Tienes dos opciones:

1. **Dejar que la app sirva `/d/`** (lo más sencillo): sustituye el bloque `location ^~ /d/ { … }` por uno
   que haga `proxy_pass http://127.0.0.1:8010;` con las mismas cabeceras `add_header`. Coste: si la app se
   cae, las URL de los QR dejan de abrir hasta que vuelva.
2. **Que nginx lea los PDF del volumen**: cambia el volumen `deca-data` por un bind mount en
   los dos servicios, `app` y `tareas` (`- /opt/deca/data:/data`, con el directorio creado y propiedad del UID del usuario `deca` del
   contenedor: `docker compose exec app id -u`) y deja el `alias` como está. La app crea `data/` y
   `public/` en 750; tras el primer arranque, ábrelos solo para atravesar (`chmod 711 /opt/deca/data
   /opt/deca/data/public`), como en la instalación con systemd. Las URL siguen abriendo aunque la app
   esté caída.

Actualizar (con copia previa: el arranque migra el esquema solo):

```bash
docker compose exec tareas python -m deca backup --destino /backups
git rev-parse HEAD                                  # apunta el commit actual: es la vuelta atrás
git pull --ff-only && docker compose up -d --build
```

Si la versión nueva falla, vuelve al commit anterior (`git checkout <commit-anterior> && docker compose up -d
--build`). Si además migró el esquema (lo dice el CHANGELOG), restaura también la copia que acabas de hacer («Restaurar
la BD con Docker»): una versión anterior arranca sobre el esquema nuevo sin quejarse, pero no está probada con él.

Órdenes de mantenimiento: `docker compose exec app python -m deca --help`.

## systemd + nginx

Ejemplo en Debian/Ubuntu con la app en `/opt/deca`, usuario de sistema `deca` y Python 3.12 (Ubuntu 24.04 lo trae:
`apt install python3.12-venv`; Debian 12 trae la 3.11 y Debian 13 la 3.13, así que ahí hay que instalar la 3.12 aparte). Todo como
root salvo donde se indica `sudo -u deca`. Los ficheros de ejemplo están en [`deploy/`](../deploy/).

El código y el entorno virtual son de root; el usuario `deca` solo escribe en `data/` (BD, PDF, fotos y la
configuración) y `logs/`. Así la app no puede reescribir el código ni `deploy/deploy.sh`, que se ejecuta como root.

### 1. Usuario y código

```bash
useradd --system --home-dir /opt/deca --shell /usr/sbin/nologin deca
git clone <url-de-este-repositorio> /opt/deca      # de root: no hagas chown a deca
```

### 2. Entorno virtual

```bash
python3.12 -m venv /opt/deca/.venv
/opt/deca/.venv/bin/pip install -r /opt/deca/requirements.txt
/opt/deca/.venv/bin/python -m compileall -q /opt/deca/deca    # la app no puede escribir los .pyc
```

`requirements.txt` se genera desde `uv.lock` (`uv export --no-dev --no-emit-project`); si
prefieres `uv`, `uv sync --no-dev --frozen` en `/opt/deca` da el mismo entorno. En ese caso cambia también la
línea de `pip install` de `deploy/deploy.sh` por esa orden: el script supone el entorno de `pip`.

### 3. Fichero de configuración

La configuración (`/opt/deca/data/deca.env`, permisos 600, del usuario `deca`) la escribe el asistente en el
paso 5; la unidad systemd y el cron la buscan ahí (`DECA_CONFIG`). Si prefieres escribirla a mano, parte de
`.env.example`: como mínimo `BASE_URL=https://deca.example.com` y los tres
`EMPRESA_*` y, si la usas, `OPENROUTER_API_KEY`. `SECRET_KEY` es opcional: sin ella, la app genera
`data/secret_key`.

### 4. Directorios y permisos

nginx (`www-data`) tiene que poder atravesar `/opt/deca` → `data` → `public/` para servir `/d/*.pdf`
directamente desde disco, y nada más:

```bash
mkdir -p /opt/deca/data/public /opt/deca/logs /opt/backups/deca
chown deca:deca /opt/deca/data /opt/deca/data/public /opt/deca/logs && chmod 750 /opt/deca/logs
chown deca:deca /opt/backups/deca && chmod 700 /opt/backups/deca
chmod 755 /opt/deca
chmod 711 /opt/deca/data          # se atraviesa, pero nadie más lista ni lee el resto
chmod 711 /opt/deca/data/public   # PDF 0644 legibles por nginx, pero nadie lista los UUID activos
```

El servicio corre con `UMask=0027`, así que fotos, archivo y copias de terceros no son legibles por otros
usuarios. Crea `data/public` a mano como arriba: si lo crea la app, nacerá con 750 y nginx no podrá leerlo.

### 5. Configuración, base de datos y primer usuario

```bash
cd /opt/deca && sudo -u deca env DECA_CONFIG=/opt/deca/data/deca.env .venv/bin/python -m deca configurar
```

El asistente escribe `/opt/deca/data/deca.env` (600, del usuario `deca`), migra la BD y crea el usuario de
oficina. Se puede repetir: conserva lo configurado y no duplica el usuario. Para cambiar un valor ya puesto,
`--forzar`. Cualquier otra orden a mano (`estado`, `telegram-webhook`…) va igual: como `deca`, desde
`/opt/deca` y con `DECA_CONFIG=/opt/deca/data/deca.env`.

### 6. Servicio

```bash
cp /opt/deca/deploy/deca.service /etc/systemd/system/deca.service
systemctl daemon-reload
systemctl enable --now deca
curl -fsS http://127.0.0.1:8010/healthz
```

### 7. Certificado y nginx

Obtén el certificado (ejemplo con Let's Encrypt; `certbot --nginx` o `certbot certonly --webroot -w
/var/www/html -d deca.example.com`). Después:

```bash
cp /opt/deca/deploy/nginx-deca.conf /etc/nginx/sites-available/deca
sed -i 's/deca.example.com/tu.dominio.es/g' /etc/nginx/sites-available/deca
ln -s /etc/nginx/sites-available/deca /etc/nginx/sites-enabled/deca
nginx -t && systemctl reload nginx
```

El vhost declara sus propias zonas `limit_req` (`deca_general`, `deca_api`, `deca_login`); si ya las
tienes en `nginx.conf`, borra esas líneas. No dejes copias `.bak` dentro de `sites-enabled/`: nginx carga
todo lo que haya ahí. Si hay un CDN o proxy delante de nginx que termine el TLS, la versión mínima de TLS
se configura también allí.

Lo que el vhost protege y no conviene quitar:

- `location ^~ /d/` con `alias` a `data/public/`, sin caché y con `Content-Security-Policy: sandbox`.
- `location = /login` con `limit_req` estricto.
- `location ^~ /c/` y `location ^~ /telegram/webhook/` **sin access log**: llevan un secreto en la ruta.
- `location ^~ /api/viajes { return 404; }`: la exportación solo se usa desde la propia máquina.

### 8. Cron

```bash
cp /opt/deca/deploy/deca.cron /etc/cron.d/deca
chmod 644 /etc/cron.d/deca
cp /opt/deca/deploy/deca.logrotate /etc/logrotate.d/deca     # rotación semanal de /opt/deca/logs
```

Las horas de `/etc/cron.d/` van en la zona horaria **del sistema** (en un servidor suele ser UTC). No
confíes en `CRON_TZ`. Al día siguiente, comprueba que existen `/opt/deca/logs/tareas.log` y
`/opt/deca/logs/backup.log` y que hay una copia nueva en `/opt/backups/deca/`; `python -m deca estado` muestra
la última tarea diaria y la última copia. Si alguna de las dos pasa más de 26 h sin hacerse, `vigilar` (cada
5 min) lo avisa por Telegram a oficina y lo deja en `logs/vigilar.log`; recuerda cada 6 h mientras siga así.

### 9. Verificación

```bash
curl -sI https://deca.example.com/healthz                                         # 200
curl -sI https://deca.example.com/d/00000000-0000-4000-8000-000000000000.pdf      # 404
curl -sI https://deca.example.com/d/                                              # 403 o 404, nunca un listado
curl -sI https://deca.example.com/api/viajes                                      # 404
openssl s_client -connect deca.example.com:443 -tls1_1 -cipher 'DEFAULT:@SECLEVEL=0' </dev/null  # debe fallar el handshake
```

Rellena las fichas (cargador, vehículo), genera un DeCA de prueba y comprueba su URL pública:

```bash
curl -sI https://deca.example.com/d/<uuid>.pdf   # 200, content-type: application/pdf, cache-control: no-store
```

Y escanea el QR con un móvil sin sesión: tiene que descargar el PDF directamente.

Configura el monitor y el latido: [Monitor y alertas](#monitor-y-alertas).

### Actualizar

```bash
sudo bash /opt/deca/deploy/deploy.sh
```

Copia la BD (con el código aún instalado, en la ruta que diga la configuración, también con otro `DATA_DIR`) y
solo entonces hace `git pull --ff-only` e instala dependencias como dueño del código (root), migra como `deca`,
reinicia y espera a `/healthz`. Si la copia falla, no cambia nada; si algo falla después del pull, imprime los
comandos para volver a la versión anterior (no los ejecuta). No toca nginx, cron ni systemd: si cambian los
ficheros de `deploy/`, cópialos a mano (pasos 6–8). Rutas y usuario se pueden cambiar con `DECA_APP_DIR`,
`DECA_USER`, `DECA_BACKUP_DIR`, `DECA_PORT` y `DECA_CONFIG`.

### Actualizar desde una instalación anterior (código del usuario `deca`)

Hasta ahora el código era de `deca` y la configuración estaba en `/opt/deca/.env`. `deploy.sh` sigue
funcionando así, pero avisa: el usuario de la app podía modificar el guion que root ejecuta. Para pasar al
esquema nuevo, una vez:

```bash
systemctl stop deca
mv /opt/deca/.env /opt/deca/data/deca.env           # conserva dueño (deca) y permisos (600)
chown root:root /opt/deca
# todo lo de /opt/deca menos data/ y logs/ pasa a root (nunca chown -R de /opt/deca entero)
find /opt/deca -mindepth 1 -maxdepth 1 ! -name data ! -name logs -exec chown -R root:root {} +
cp /opt/deca/deploy/deca.service /etc/systemd/system/deca.service
cp /opt/deca/deploy/deca.cron /etc/cron.d/deca   # o, si lo tenías retocado, añádele la línea DECA_CONFIG=…
systemctl daemon-reload && sudo bash /opt/deca/deploy/deploy.sh
```

## Bot de Telegram (opcional)

1. En Telegram, `@BotFather` → `/newbot`. Copia el token a `TELEGRAM_BOT_TOKEN` y el usuario del bot (sin
   `@`) a `TELEGRAM_BOT_USERNAME`. Genera el secreto del webhook con `openssl rand -hex 32` →
   `TELEGRAM_WEBHOOK_SECRET`. Opcional: `/setcommands` con `hoy - DeCA de hoy`.
2. Reinicia la app y registra el webhook (usa `BASE_URL`; repítelo si cambian `BASE_URL` o el secreto):
   ```bash
   cd /opt/deca && sudo -u deca env DECA_CONFIG=/opt/deca/data/deca.env .venv/bin/python -m deca telegram-webhook
   docker compose exec app python -m deca telegram-webhook                      # Docker
   ```
   `python -m deca estado` dice `telegram: sí`. Telegram tiene que poder llegar a `https://deca.example.com/telegram/webhook/…`.
3. **Grupo de oficina (opcional):** crea un grupo, añade el bot, obtén su `chat_id` (empieza por `-100`) y
   ponlo en `TELEGRAM_OFICINA_CHAT_ID`.
4. **Vincular a un usuario:** en la app, «Vincular Telegram» muestra un código de 6 caracteres; el usuario
   abre el bot y envía `/start CODIGO`. Prueba: `python -m deca telegram-probar --usuario <usuario>`.
5. Con el chat vinculado, una foto del albarán al bot crea un borrador (el bot nunca genera el DeCA); `/hoy`
   lista los DeCA del día y `/pin` da un PIN nuevo si se olvida.

Los avisos (generar, modificar, anular, importar) se encolan en la misma transacción; al conductor le llegan al
momento y a los chats de oficina, en tanda ordenada por fecha tras `TELEGRAM_OFICINA_ESPERA_MIN` minutos;
la orden `telegram-cola` (cron cada minuto, o el servicio `tareas` en Docker) reintenta hasta 5 veces. Telegram
caído nunca bloquea un DeCA.

## Monitor y alertas

Dos comprobaciones externas, porque cada una ve cosas distintas:

1. **La app responde:** un monitor HTTP (Uptime Kuma, el de tu proveedor…) contra
   `https://deca.example.com/healthz` cada 5 minutos, con GET o HEAD. Si la app cae, los conductores no pueden
   emitir y la inspección no descarga los PDF. `/healthz` dice si la app y su BD responden y da 503 si la app
   lleva 5 errores 500/503 en 15 min (vuelve a 200 sola al pasar la ventana; con Docker, la marca `unhealthy`
   mientras tanto, sin reiniciarla).
2. **Las tareas funcionan (latido):** `/healthz` no ve si el cron o el servicio `tareas` se han parado (sin
   ellos no se retiran las URL vencidas ni se purga ni se copia). Crea un control de latidos en un monitor
   externo (healthchecks.io, o un monitor «Push» de Uptime Kuma) con periodo de 5 minutos y un margen de
   15–30, y pon su URL en `HEARTBEAT_URL`. `vigilar` la llama cada 5 minutos mientras no haya ningún fallo de
   la máquina (la app no responde en su `/healthz`, lectura de fotos caída, tarea diaria, copia o copia
   completa con más de 26 h, cola de Telegram atascada más de 30 min): si las tareas se paran o algo de eso
   falla, el latido falta y el monitor te avisa por su canal (correo, SMS…), con o sin Telegram. Con el latido,
   el monitor HTTP del punto 1 es un respaldo: el latido ya cubre la app caída.

Con el bot de Telegram activo, `vigilar` avisa además a oficina del motivo concreto y lo recuerda mientras dure.
Sin `HEARTBEAT_URL`, si se paran las tareas o la propia vigilancia nadie se entera (con Telegram tampoco: lo
manda `vigilar`); sin ninguno de los dos, las alertas solo quedan en el log. `python -m deca estado` (línea
`alertas:`) y el arranque de la app lo avisan.

Prueba que el aviso llega: para el servicio de tareas (`docker compose stop tareas`, o comenta el cron) y espera
a que el monitor dé el latido por perdido; luego vuelve a arrancarlo.

## Copias

- **BD diaria:** `python -m deca backup --destino <carpeta>` hace una copia consistente de SQLite y borra
  las de más de 30 días. Está en el cron de ejemplo y en el servicio `tareas` de Docker. **No lleva los PDF
  archivados ni las fotos.**
- **Copia completa cifrada (actívala):** `python -m deca backup-externo --destino <carpeta>` empaqueta
  BD + `pdf/` + `fotos/` + `terceros/` en un `.tar.gz.p7m` cifrado con `openssl cms` para el certificado X.509
  de `BACKUP_EXTERNO_CERTIFICADO` (o el de `--certificado`). Los PDF archivados no se pueden regenerar idénticos
  (la BD solo guarda su hash): sin esta copia, perder el disco es perder el archivo que hay que conservar un
  año. El cron de ejemplo y el servicio `tareas` la lanzan cada día; sin certificado no hacen nada. Con él,
  `vigilar` avisa si pasa más de 26 h sin hacerse. En el servidor solo está el certificado público; la clave
  privada se guarda fuera (en dos sitios: sin ella las copias no se abren). Borra de `<carpeta>` las de más de
  30 días: sácalas de la máquina con un método que no replique ese borrado (`rclone copy`, no `rclone sync`).

  ```bash
  # una vez, fuera del servidor
  openssl req -x509 -newkey rsa:4096 -nodes -days 3650 -subj "/CN=deca-backup" \
      -keyout clave-privada.pem -out certificado-publico.pem
  ```

  Con systemd:

  ```bash
  install -d -m 755 /etc/deca && install -m 644 certificado-publico.pem /etc/deca/backup-externo.pem
  install -d -o deca -g deca -m 750 /opt/backups/deca-externo
  echo 'BACKUP_EXTERNO_CERTIFICADO=/etc/deca/backup-externo.pem' >> /opt/deca/data/deca.env
  systemctl restart deca
  ```

  Con Docker (el certificado va en el volumen; la línea, en el fichero de entorno junto a `docker-compose.yml`):

  ```bash
  docker compose exec -T app sh -c 'cat > /data/backup-externo.pem' < certificado-publico.pem
  echo 'BACKUP_EXTERNO_CERTIFICADO=/data/backup-externo.pem' >> .env
  docker compose up -d
  docker compose exec tareas python -m deca backup-externo --destino /backups/externo   # primera, ya
  ```

  `python -m deca estado` dice `copia_completa: sí` y la fecha de `ultima_copia_completa`.

  Descifrar (fuera del servidor): `openssl cms -decrypt -binary -inform DER -inkey clave-privada.pem -in <copia>.tar.gz.p7m -out deca.tar.gz`.

La conservación mínima de un año no debe depender de un solo disco: lleva las copias fuera y prueba a
restaurarlas de vez en cuando.

### Restaurar la BD

```bash
systemctl stop deca
cd /opt/deca/data
T=$(date +%Y%m%d-%H%M%S)
# -wal y -shm van con la BD vieja: si se quedan, SQLite los aplica ENCIMA de la copia restaurada
for f in deca.sqlite deca.sqlite-wal deca.sqlite-shm; do [ -e $f ] && mv $f $f.antes-restaurar-$T; done
install -o deca -g deca -m 640 /opt/backups/deca/<copia>.sqlite /opt/deca/data/deca.sqlite
systemctl start deca && curl -fsS http://127.0.0.1:8010/healthz
```

### Restaurar la BD con Docker

Desde la carpeta del `docker-compose.yml`. El servicio `tareas` monta los dos volúmenes (`/data` y `/backups`):

```bash
docker compose stop app tareas
docker compose run --rm --no-deps tareas ls -l /backups          # elige la copia
docker compose run --rm --no-deps tareas sh -c '
  cd /data && T=$(date +%Y%m%d-%H%M%S)
  for f in deca.sqlite deca.sqlite-wal deca.sqlite-shm; do if [ -e $f ]; then mv $f $f.antes-restaurar-$T; fi; done
  install -m 640 /backups/<copia>.sqlite /data/deca.sqlite'
docker compose start app tareas && curl -fsS http://127.0.0.1:8010/healthz
```

Al arrancar, la app migra la copia si es de una versión anterior. Los ficheros `*.antes-restaurar-*` se quedan
en el volumen hasta que los borres.

**Después de restaurar, revisa los PDF públicos.** La copia no sabe nada de los DeCA emitidos después de hacerla,
pero sus PDF siguen en `public/` y sus URL siguen abriendo; además, la numeración vuelve atrás y el siguiente DeCA
puede repetir número con otro contenido. Esta orden lista los PDF públicos que la BD restaurada no tiene activos
(con Docker, precedida de `docker compose exec app`; con systemd, como `deca` desde `/opt/deca` con el python del
venv y `DECA_CONFIG=/opt/deca/data/deca.env`):

```bash
python -c "import sqlite3;from deca.config import Settings;s=Settings();a={r[0] for r in sqlite3.connect(s.db_path).execute('select uuid_url from decas where url_activa=1')};[print(p) for p in sorted(s.public_dir.glob('*.pdf')) if p.stem not in a]"
```

La app no los borra sola: pueden ser DeCA válidos que un camión lleva a bordo. Decide tú cuáles retirar (y vuelve
a emitir los que hagan falta).

### Restaurar la copia completa

Tras perder el disco o el volumen: BD, PDF archivados, fotos y DeCA de terceros. Elige la copia por fecha, la
última de **antes** de la pérdida: si el servicio `tareas` siguió en marcha, ha hecho copias de la instalación
vacía, mucho más pequeñas. Descifra la copia fuera del
servidor (arriba) y sube `deca.tar.gz`. La copia no lleva `data/public` (son duplicados del archivo):
`republicar` vuelve a publicar, desde el archivo y comprobados contra su hash, los PDF de los DeCA con la URL
activa. La configuración (`deca.env`), `secret_key` y el certificado no van en la copia: si se perdieron con el
disco o el volumen, antes de restaurar vuelve a ejecutar `configurar` (con los mismos datos de empresa y
`BASE_URL`) y a instalar el certificado (arriba). Por eso conviene guardar fuera de la máquina, junto a la clave
privada, una copia de `deca.env` (lleva secretos: trátala como la clave) y del certificado público. Sin
`secret_key` solo se cierran las sesiones abiertas.

Con systemd:

```bash
systemctl stop deca
cd /opt/deca/data && T=$(date +%Y%m%d-%H%M%S)
for f in deca.sqlite deca.sqlite-wal deca.sqlite-shm pdf fotos terceros; do [ -e $f ] && mv $f $f.antes-restaurar-$T; done
tar -xzf /ruta/a/deca.tar.gz -C /opt/deca/data --no-same-owner
chown -R deca:deca deca.sqlite pdf fotos terceros && chmod 640 deca.sqlite
cd /opt/deca && sudo -u deca env DECA_CONFIG=/opt/deca/data/deca.env .venv/bin/python -m deca republicar
systemctl start deca && curl -fsS http://127.0.0.1:8010/healthz
```

Con Docker:

```bash
docker compose stop app tareas
docker compose run --rm --no-deps -T tareas sh -c 'cat > /backups/restaurar.tar.gz' < deca.tar.gz
docker compose run --rm --no-deps tareas sh -c '
  cd /data && T=$(date +%Y%m%d-%H%M%S)
  for f in deca.sqlite deca.sqlite-wal deca.sqlite-shm pdf fotos terceros; do if [ -e $f ]; then mv $f $f.antes-restaurar-$T; fi; done
  tar -xzf /backups/restaurar.tar.gz -C /data && cd /app && python -m deca republicar && rm /backups/restaurar.tar.gz'
docker compose start app tareas && curl -fsS http://127.0.0.1:8010/healthz
```

`republicar` sale con error y lista los ids si algún DeCA con la URL activa no tiene su PDF archivado o no
coincide con el emitido: vuelve a emitirlos (modificar). Después, revisa los PDF públicos como en «Restaurar la
BD».

# Configuración

Toda la configuración sale de variables de entorno, del fichero de `DECA_CONFIG` o de un fichero `.env` en el
**directorio de trabajo** desde el que se lanza la app. Docker y la instalación con systemd usan `DECA_CONFIG`
(`/data/deca.env` y `/opt/deca/data/deca.env`): los comandos de mantenimiento a mano llevan esa variable.
La fuente de verdad es `deca/config.py` (`Settings`): cada campo se fija con la variable homónima en
mayúsculas. Las variables de entorno ganan a las del `.env`.

El asistente `python -m deca configurar` escribe los datos básicos (empresa, URL, claves) en el `.env` del
directorio de trabajo o, si está definida, en el fichero de `DECA_CONFIG` (la imagen Docker la fija en
`/data/deca.env`, dentro del volumen; la unidad systemd de ejemplo, en `/opt/deca/data/deca.env`). Orden de prioridad: entorno del proceso > fichero de `DECA_CONFIG` >
`.env` > valor por defecto. Si `DECA_CONFIG` apunta a un fichero que no existe, se avisa en el log al arrancar la
app y en `estado`, y se sigue con el resto. `python -m deca estado` enseña lo que la app ve, sin secretos.

Reglas generales:

- Sin comillas. Cuidado con `$`: Docker Compose (`env_file`) sustituye por una variable un `$` seguido de letras
  o de `{`; el lector del `.env` de la app, solo `${…}` (`$HOME` llega tal cual). Un `$` al final de una regex llega intacto
  (comprobado con compose y con el `.env`). En compose, `$$` da un `$` literal.
- En expresiones regulares usa `[0-9]` en vez de `\d`: con compose y con el lector de la app la barra llega
  intacta (comprobado). La unidad systemd de ejemplo ya no carga el fichero con `EnvironmentFile`: lo lee la app.
- `PESO_MAX_CARGA_KG=` vacía equivale a no definirla. El resto de variables numéricas no pueden quedar vacías (impiden arrancar): coméntalas para usar su valor por defecto.
- La app no arranca, y nombra la variable, si una URL (`BASE_URL`, `OPENROUTER_BASE_URL`, `TELEGRAM_API_BASE`) no
  empieza por `https://` o `http://` o no se puede analizar, si `BASE_URL` lleva ruta (es solo el origen), si `ZONA_HORARIA` no existe, o si `SESION_DIAS`, un
  `*_TIMEOUT_S`, `OPENROUTER_TIMEOUT_PRINCIPAL_S`, `OPENROUTER_PRESUPUESTO_S` o `PESO_MAX_CARGA_KG` no es mayor
  que 0, si `TELEGRAM_OFICINA_ESPERA_MIN` u `ORIGINALES_MAX` es negativo o si `COHERENCIA_UMBRAL_SIMILITUD` no
  está entre 0 y 1.
- Tras cambiar la configuración, reinicia la app: `systemctl restart deca`; con Docker, `docker compose restart` si
  cambiaste `/data/deca.env` (el del asistente) y `docker compose up -d` si cambiaste el `.env` junto a
  `docker-compose.yml` (o `DECA_ENV_FILE`): `restart` no vuelve a leer ese fichero.

## Básicas

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `SECRET_KEY` | `cambia-esta-clave-en-produccion` | Firma las cookies de sesión (mín. 16 caracteres). Si falta o es una clave de ejemplo (son públicas), la app genera una aleatoria en el primer arranque y la guarda en `DATA_DIR/secret_key` (600); cópiala en las copias de seguridad o las sesiones caducarán al restaurar. Genera una con `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `BASE_URL` | `http://127.0.0.1:8010` | Origen público **exacto** con el que se abre la app, sin barra final (`https://deca.example.com`). Va dentro del QR de cada PDF y se compara con la cabecera `Origin` de cada POST que no traiga `Sec-Fetch-Site` (los navegadores solo la mandan por `https://` o a `localhost`; por `http://` a otra máquina cuenta `Origin`): un `Origin` distinto da 403, así que, si no coincide con lo que ve el navegador, los formularios pueden dar 403. Con `https://`, la cookie de sesión lleva `Secure` y no funciona por `http`. |
| `DATA_DIR` | `data` | Carpeta de datos: `deca.sqlite`, `pdf/` (archivo), `public/` (PDF servidos), `fotos/`, `terceros/`… Con Docker, `docker-compose.yml` la fija en `/data`. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP (o lista separada por comas) del proxy inverso cuyas cabeceras `X-Forwarded-*` acepta `python -m deca serve`. Cambia la IP del cliente que ven los logs y el freno del login (límite por usuario e IP; con la IP del proxy equivale al límite por usuario). Las URL se construyen siempre con `BASE_URL`. Con nginx en la misma máquina, `127.0.0.1`; con Docker, la puerta de enlace de la red del contenedor (la IP que aparece en los logs de acceso, p. ej. `172.18.0.1`). La unidad systemd de ejemplo lo lee como el resto (arranca `python -m deca serve` con `DECA_CONFIG`): si el proxy está en otra máquina, ponlo en la configuración. |
| `APP_NOMBRE` | `DeCA` | Nombre de la app en la interfaz web (títulos y cabecera). |
| `CODIGO_FUENTE_URL` | `https://github.com/SeveCod/deca-oss` | Enlace «Código fuente» del pie de todas las páginas (AGPL-3.0 §13: quien usa la app por la red tiene que poder conseguir su código). Si has modificado la app, pon la URL de tu copia. |
| `SESION_DIAS` | `7` | Duración de la cookie de sesión. |
| `ZONA_HORARIA` | `Europe/Madrid` | Zona de presentación de fechas. En la BD todo se guarda en UTC. |

## Transportista efectivo

Una instalación emite como **un solo** transportista efectivo (art. 6.b), que sale en todos los PDF.

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `EMPRESA_RAZON_SOCIAL` | `PENDIENTE` | Razón social (p. ej. `Transportes Ejemplo S.L.`). |
| `EMPRESA_NIF` | `PENDIENTE` | NIF (p. ej. `B00000000`). También se usa para comprobar que un DeCA de tercero te nombra como transportista. |
| `EMPRESA_DOMICILIO` | `PENDIENTE` | Domicilio social. El art. 6 b) no lo exige: vacío (`EMPRESA_DOMICILIO=`) vale; `PENDIENTE` impide emitir (sin configurar). |

Mientras alguno siga en `PENDIENTE`, la app lo avisa en pantalla, no deja generar DeCA y `python -m deca estado`
dice `empresa_completa: no`.

## Lectura del albarán (OpenRouter)

Sin `OPENROUTER_API_KEY` no hay llamadas a la red: la foto se guarda como prueba y los datos se rellenan
a mano.

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | vacío | Clave de OpenRouter. Nunca se escribe en los logs. |
| `OPENROUTER_MODEL` | `google/gemini-3.6-flash` | Modelo con visión y salida JSON estructurada que lee la foto. |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | Punto de acceso de la API (cámbialo solo para pruebas). |
| `OPENROUTER_REASONING_EFFORT` | `minimal` | Esfuerzo de razonamiento (`reasoning.effort`) al leer la foto; vacío = el del modelo. Si el proveedor lo rechaza, la lectura se repite una vez sin él. |
| `OPENROUTER_TIMEOUT_S` | `60` | Tiempo máximo de la lectura de la foto cuando no hay modelo de respaldo, y siempre de la lectura del PDF de un DeCA ajeno. |
| `OPENROUTER_MODEL_RESPALDO` | vacío | Modelo para reintentar ante un fallo transitorio; vacío = sin reintento. |
| `OPENROUTER_TIMEOUT_PRINCIPAL_S` | `30` | Con respaldo: tiempo máximo del primer intento. |
| `OPENROUTER_PRESUPUESTO_S` | `80` | Tiempo total para leer las fotos de una subida, haya respaldo o no (con respaldo, los dos intentos caben en él); `OPENROUTER_TIMEOUT_S` por encima de este valor no tiene efecto en la lectura de la foto. Mantenlo por debajo del `proxy_read_timeout` del proxy (90 s en el vhost de ejemplo). |
| `EXTRACCION_PISTAS` | vacío | Texto libre que se añade al final del prompt de visión con pistas de los albaranes de tus cargadores habituales (dónde va el peso, cómo es el nº de albarán…). Vacío = solo el prompt genérico. |

Todas las peticiones a OpenRouter van con `provider.zdr = true` (solo proveedores con retención cero).

## DeCA emitidos por terceros

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `OPENROUTER_MODEL_TEXTO` | `google/gemini-3.6-flash` | Modelo de **solo texto** que lee el texto extraído del PDF de un DeCA ajeno. La decisión final la toma una validación determinista, no el modelo. |
| `IMPORTACION_TIMEOUT_S` | `15` | Tiempo máximo de cada conexión o lectura al descargar el PDF ajeno; la descarga entera está limitada a 30 s. |
| `ALBARAN_DECA_PAPEL_REGEX` | vacío | Expresión regular (p. ej. `^ABC/[0-9]+$`) (sin distinguir mayúsculas, `re.search`) contra el nº de albarán leído y el texto de cada QR descifrado de la foto. Sirve para un cargador que emite su propio DeCA: si su QR no lleva a un PDF descargable, vale su albarán en papel; la app no emite un DeCA propio para esa foto y pide al conductor que guarde el papel y lo entregue en oficina. Un patrón inválido impide arrancar. Vacío = la regla no existe. Lo fija solo el administrador; evita patrones con repeticiones anidadas (`(a+)+`), que podrían tardar mucho con textos de QR raros. |
| `OFICINA_TELEFONO` | vacío | Teléfono del botón «Llamar a la oficina» cuando un DeCA de tercero tiene un problema. |

## Avisos de coherencia en la revisión

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `PESO_MAX_CARGA_KG` | sin definir | Peso máximo de carga útil por línea (kg) a partir del cual se avisa en la revisión. La carga útil de la ficha del vehículo, si la tiene, manda sobre este valor. Sin ninguno de los dos no se avisa de máximo (sí de pesos muy bajos, que suelen ser toneladas tecleadas como kg). |
| `COHERENCIA_UMBRAL_SIMILITUD` | `0.8` | Similitud (0–1) con un origen, destino o naturaleza ya usados a partir de la cual se sugiere el valor conocido en vez de avisar de que es nuevo. |

## Bot de Telegram (opcional)

Con `TELEGRAM_BOT_TOKEN` o `TELEGRAM_WEBHOOK_SECRET` vacíos el bot está desactivado: no hay llamadas a
Telegram, el webhook da 404 y no se encolan avisos. Puesta en marcha: [INSTALL.md](INSTALL.md#bot-de-telegram-opcional).

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | vacío | Token que da `@BotFather`. |
| `TELEGRAM_WEBHOOK_SECRET` | vacío | Secreto del webhook: 32 caracteres o más y solo `A-Z a-z 0-9 _ -` (lo que admite Telegram); si no, la app no arranca. Genera uno con `openssl rand -hex 32` (el asistente lo hace solo). Va en la ruta y en la cabecera `X-Telegram-Bot-Api-Secret-Token`. |
| `TELEGRAM_BOT_USERNAME` | vacío | Usuario del bot sin `@`, para los enlaces `t.me/…` de la pantalla de vinculación. |
| `TELEGRAM_OFICINA_CHAT_ID` | vacío | `chat_id` de un grupo de oficina que recibe todos los avisos (empieza por `-100`). Vacío = solo los usuarios vinculados. |
| `TELEGRAM_OFICINA_ESPERA_MIN` | `2` | Minutos sin avisos nuevos antes de mandar a oficina la tanda, ordenada por fecha de transporte. Los conductores los reciben al instante. `0` = al instante. |
| `TELEGRAM_API_BASE` | `https://api.telegram.org` | Punto de acceso de la Bot API (solo para pruebas). |
| `TELEGRAM_TIMEOUT_S` | `20` | Tiempo máximo de cada llamada a Telegram. |

## Alertas y copias

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `HEARTBEAT_URL` | vacío | URL de un monitor externo de latidos (healthchecks.io, el «push» de Uptime Kuma…). `vigilar` le hace un GET cada 5 minutos **si no hay ningún fallo de la máquina** (app que no responde en `APP_HEALTHZ_URL`, lectura de fotos caída, tarea diaria, copia o copia completa sin hacerse en 26 h, cola de Telegram atascada más de 30 min); los reintentos de un conductor o un login frenado no lo cortan. Si el cron o el servicio `tareas` se paran, la cola de Telegram no avanza o algo de eso falla, el latido falta y el monitor avisa, también sin Telegram. Lleva el token del monitor: no se escribe en los logs. Una URL mal escrita impide arrancar. Vacío = sin latido; `estado` y el arranque lo avisan (sin latido, si se paran las tareas o la propia vigilancia nadie se entera, haya o no Telegram). |
| `APP_HEALTHZ_URL` | `http://127.0.0.1:8010/healthz` | `/healthz` de la propia app, que `vigilar` consulta en cada pasada: si no da 200 (app caída, BD ilegible o 5 errores 500/503 en 15 min), avisa por Telegram y corta el latido, así que el monitor de `HEARTBEAT_URL` avisa también de la app caída. Con Docker, `docker-compose.yml` lo fija en `http://app:8010/healthz` para el servicio `tareas`. Vacío = no se comprueba. |
| `BACKUP_EXTERNO_CERTIFICADO` | vacío | Ruta del certificado X.509 público (PEM) de la copia completa cifrada diaria (`backup-externo`: BD + `pdf/` + `fotos/` + `terceros/`). El cron de ejemplo y el servicio `tareas` la lanzan cada día; sin certificado no hacen nada y solo se copia la BD (`estado` y el arranque lo avisan). Con él, `vigilar` avisa si pasa más de 26 h sin hacerse. Con Docker, deja el certificado en el volumen (`/data/backup-externo.pem`). Cómo crearlo y restaurar: [INSTALL.md](INSTALL.md), «Copias». |

## Exportación de viajes (opcional)

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `DECA_EXPORT_TOKEN` | vacío | Activa `GET /api/viajes?desde=AAAA-MM-DD&hasta=AAAA-MM-DD` con `Authorization: Bearer <token>` (32 caracteres o más; si no, la app no arranca): JSON (contrato `deca-portes/1`) con la última versión de cada DeCA y sus movimientos, para un programa de gestión propio. Vacío = 404; token malo = 401. La app no puede distinguir el origen de la petición detrás de un proxy: **bloquea `/api/viajes` en el proxy público** y llama a `http://127.0.0.1:8010/api/viajes` desde la propia máquina. |

## Plazos y datos

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `DIAS_ENTREGA_AUTOMATICA` | `10` | Días desde la creación del DeCA (o su fecha de transporte, si es posterior) tras los que la tarea diaria lo da por entregado y retira su URL pública. La Resolución permite retirarla 7 días naturales después de terminar el servicio: con menos de 7 la app no arranca. |
| `MESES_RETENCION` | `13` | Meses que se conservan PDF, fotos y copias de un DeCA finalizado antes de purgarlos. La norma exige al menos un año: con menos de 12 la app no arranca. Las filas de la BD y la auditoría no se borran nunca (ver [LEGAL.md](LEGAL.md)). |
| `ORIGINALES_MAX` | `0` | Solo para medir: guarda hasta N fotos tal como las sube el móvil en `data/originales/`; se purgan a los 14 días. `0` = apagado. |

## Variables de las órdenes de mantenimiento

No son campos de `Settings`. `DECA_CONFIG` la lee cualquier proceso que cargue la configuración (también la app web); `DECA_PIN_OFICINA`, solo `configurar`.

| Variable | Para qué |
| --- | --- |
| `DECA_CONFIG` | Fichero de configuración adicional, por encima del `.env` (ver arriba). Lo escribe `configurar`; la imagen Docker la fija en `/data/deca.env`. `configurar --env` con un fichero distinto da error. |
| `DECA_PIN_OFICINA` | PIN del primer usuario de oficina para `configurar` sin terminal (CI, scripts). Sin ella y sin terminal, el PIN se lee de la entrada estándar. |

## Ficheros opcionales en `DATA_DIR`

- `destinos_sugeridos.csv`: lista fija de destinos para el autocompletado del formulario, con una columna
  `destino`. Se suma a los destinos ya usados. No la subas a git si lleva datos de personas.


# Cambios

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/); versiones según
[SemVer](https://semver.org/lang/es/).

## Sin publicar

### Añadido
- Latido para un monitor externo (`HEARTBEAT_URL`): `vigilar` lo manda cada 5 minutos si no hay fallos de la
  máquina. Si el cron o el servicio `tareas` se paran (antes `/healthz` seguía en 200 y nadie se enteraba), o la
  lectura, la tarea diaria o las copias fallan, el monitor avisa, también sin Telegram. `vigilar` avisa además si
  la cola de avisos de Telegram lleva más de 30 min sin avanzar (`telegram-cola` no corre) o si la propia app no
  responde en su `/healthz` (`APP_HEALTHZ_URL`; en Docker, `http://app:8010/healthz`): un solo monitor de
  latidos cubre la app y las tareas. `/healthz` da 503 (`"motivo": "errores"`) tras 5 errores 500/503 en
  15 min, así que una ráfaga de errores de la web también avisa (antes solo iba al log). `estado` (línea `alertas:`) y el arranque avisan si falta `HEARTBEAT_URL`
  (con Telegram también: si se para `vigilar`, nadie lo manda). docs/INSTALL.md, «Monitor y alertas».
- Copia completa cifrada diaria con `BACKUP_EXTERNO_CERTIFICADO`: el cron de ejemplo y el servicio `tareas` lanzan
  `backup-externo` cada día (sin certificado no hace nada; `estado` y el arranque avisan de que los PDF archivados
  no tienen copia) y `vigilar` avisa si pasa más de 26 h sin hacerse. `estado` muestra `ultima_copia_completa` y
  dice `copia_completa: no (falta el certificado)` si el fichero no existe (p. ej. tras perder el volumen de Docker).
- `python -m deca republicar`: tras restaurar una copia completa, rehace los PDF públicos de los DeCA con la URL
  activa desde su archivo, comprobados contra su hash. Restauración completa documentada y probada (INSTALL.md).
- Enlace «Código fuente» en el pie de todas las páginas (AGPL-3.0 §13), configurable con `CODIGO_FUENTE_URL`
  (por defecto, el repositorio original; si has modificado la app, pon el de tu copia).

### Cambiado
- Docker: el servicio `app` monta también el volumen de copias (`/backups`); antes una copia lanzada con
  `docker compose exec app` acababa en un volumen anónimo y `estado` la daba por buena.
- Los errores de configuración ya no repiten el valor rechazado (podía ser un secreto).
- Interno: los estados desde los que se modifica o anula un DeCA y los que no son documentos están en constantes
  (`ESTADOS_MODIFICABLES`, `ESTADOS_ANULABLES`, `ESTADOS_SIN_DOCUMENTO`, `ESTADOS_FINALIZADOS`) que usan el servicio, las rutas, el bot y
  la plantilla del detalle (antes, listas copiadas a mano). La revisión de un
  formulario ilegible ya no filtra los errores del art. 6 buscando palabras en el mensaje.
- Docs: `FORWARDED_ALLOW_IPS` sí lo lee la unidad systemd de ejemplo (CONFIGURACION.md decía lo contrario).
- Cabeceras `X-Content-Type-Options: nosniff` y `Referrer-Policy: same-origin` desde la propia app (antes solo con
  la plantilla de nginx) y `X-Robots-Tag: noindex, nofollow` en los PDF públicos (`/d/`), también en la plantilla.
- El bucle `tareas` de Docker ya no repite la tarea diaria ni las copias al reiniciar el contenedor
  (`--una-vez-al-dia`, que mira la auditoría). El cron de ejemplo fija `umask 027`: los logs ya no nacen legibles
  por todos.
- `image: deca:${DECA_TAG:-latest}`: varias instalaciones en el mismo host ya no se pisan la imagen.
- Desarrollo: `mypy` (con el plugin de pydantic) en la CI.
- Docs: vuelta atrás al actualizar con Docker; el domicilio del transportista es opcional por la norma (vacío
  vale, `PENDIENTE` no).
- La CI ejecuta también los tests e2e en Chromium (Playwright fijado); un test saltado cuenta como fallo.
- Interno: la lectura de números a la española («24.500,5») está en un solo módulo, `deca/numeros.py`, que usan
  el formulario y la lectura de fotos (antes la regla del punto de miles estaba copiada en los dos).
- Cadena de suministro: la imagen base de Docker va fijada por digest y `requirements.txt` lleva los hashes de
  cada paquete (`uv export --no-dev --no-emit-project`, ya sin `--no-hashes`): pip rechaza un paquete distinto
  del probado. Dependabot actualiza los dos.
- Instalación con systemd: el código y el entorno virtual pasan a ser de root, y la configuración a
  `/opt/deca/data/deca.env` (`DECA_CONFIG` en la unidad y el cron, como en Docker). Antes el usuario `deca`
  podía reescribir el código y `deploy/deploy.sh`, que se ejecuta como root. `deploy.sh` hace git y pip como el
  dueño del código y sigue sirviendo en instalaciones anteriores (con un aviso); cómo pasar al esquema nuevo, en
  docs/INSTALL.md («Actualizar desde una instalación anterior»).
- El conductor de un DeCA tiene que ser un usuario con rol de conductor (la interfaz ya solo ofrecía esos; ahora
  lo exige también el servicio, al crear, editar y modificar). Al modificar se comprueba además que el cargador y
  el conductor existan.
- El NIF de un cargador con forma de NIF español (DNI, NIE o CIF) se comprueba con su letra o dígito de control,
  como el de la empresa; un NIF extranjero se sigue aceptando tal cual. Una ficha ya guardada con un NIF mal
  escrito no cambia, pero al editarla hay que corregirlo.
- Cotas contra errores de tecleo al emitir: una fecha de transporte a más de 31 días vista (un 2062 por 2026
  dejaba la URL pública sin retirar nunca) o un peso de más de 1.000 t no generan el DeCA. Hacia el pasado no hay
  cota.
- Si `DECA_CONFIG` apunta a un fichero que no existe, la app lo avisa en el log al arrancar y en `estado`, en vez
  de ignorarlo en silencio (los crones no lo repiten: en Docker es lo normal antes de `configurar`).
- La app rechaza con 413 (y página propia) las peticiones de más de 25 MB, el mismo tope que la plantilla de
  nginx, también si llegan por trozos sin `Content-Length`: con Docker se puede llegar a la app sin proxy.
- `vigilar`, `telegram-cola` y `releer-tercero` ya no crean una BD vacía si `DATA_DIR` apunta mal: salen con
  error y dicen que la BD no existe o no está migrada (antes fallaban con «no such table»).
- Errores de la web con página propia, en castellano y con la CSP de la app: un fallo de disco o la BD ocupada
  dan 503, un error inesperado 500, y un id no numérico en la ruta (404) o
  un formulario incompleto (422) ya no devuelven el JSON de FastAPI en inglés. Bajo `/api/` los errores son
  JSON (`ok`, `motivo`).
- La unidad systemd de ejemplo (`deploy/deca.service`) arranca con `python -m deca serve`: una configuración
  mala deja una línea en el journal en vez del traceback de pydantic, y `FORWARDED_ALLOW_IPS` sale del `.env`
  como con Docker. Al actualizar, copia la unidad nueva y haz `systemctl daemon-reload`.
- No se genera un DeCA con texto que la fuente del PDF no puede escribir (letras fuera de Latin-1/cp1252 como
  «ț» o «Ł», emojis, caracteres de control): antes salían como «■» y el dato del art. 6 dejaba de ser fiel. El
  aviso dice qué campo y qué carácter. Eñes, tildes, «ç», «à» y «€» se escriben bien.
- La app no arranca, y nombra la variable, con una URL base que no se puede analizar o que lleva ruta, una `ZONA_HORARIA`
  inexistente o un `SESION_DIAS` o un plazo `*_TIMEOUT_S` / `OPENROUTER_TIMEOUT_PRINCIPAL_S` /
  `OPENROUTER_PRESUPUESTO_S` / `PESO_MAX_CARGA_KG` que no sea mayor que 0, un `TELEGRAM_OFICINA_ESPERA_MIN` u
  `ORIGINALES_MAX` negativo o un `COHERENCIA_UMBRAL_SIMILITUD` fuera de 0–1.
  Antes fallaban tarde (traceback en la tarea diaria, URL mala impresa en el QR) o en silencio.
- La línea de comandos da un mensaje de una línea, sin traceback, ante errores de entorno: carpeta de datos sin
  permisos o que es un fichero, BD dañada o de solo lectura, ficha inexistente, PIN pedido sin terminal o
  fichero de configuración que no está en UTF-8.
- `releer-tercero --id A B …` sigue con el resto si uno falla (purgado, inexistente, sin PDF) y sale con 1.

### Corregido
- Privacidad: los valores de la query (la matrícula del filtro del listado, fechas) ya no llegan al log de accesos
  de uvicorn ni al de nginx (la plantilla define `log_format deca_sin_consulta`, sin query ni referer, y deja el
  `error_log` en `crit`: nginx copia la petición entera a cada error).
- Los logs de error de la web tapan el secreto de `/telegram/webhook/…` y de `/c/…` en la ruta, como ya hacía el
  access log.
- `/hoy` del bot enseña al conductor lo mismo que su pantalla de la web: también un DeCA generado para mañana o
  uno de otro día que sigue generado sin marcar en ruta (antes solo los «en ruta» de días anteriores).
- `serve --port` fuera de 1–65535 sale con un mensaje claro en vez del traceback de uvicorn (y `--port 0` ya no
  arranca en un puerto al azar).
- `configurar` comprueba el PIN y el usuario de oficina antes de escribir el fichero: con un PIN no válido o
  que no coincide sale sin escribir nada (antes guardaba la configuración y quedaba a medias).
- Dos mensajes engañosos: importar un DeCA de tercero con un fichero que no es una foto ya no dice «no encuentro
  un QR, acércate», sino que no es una foto; y desvincular el Telegram de un usuario que no lo tenía ya no dice
  que lo ha desvinculado (ni deja una entrada en la auditoría).
- `deploy.sh` hacía la copia previa de la BD solo si se lanzaba desde `/opt/deca`: con el `DATA_DIR` por defecto
  (relativo) desde otro directorio desplegaba sin copia.
- Un QR o una URL de DeCA ajeno malformados (IPv6 rota, puerto no numérico, caracteres de control, nombre IDNA inválido, redirección rota) daban un error 500 al
  subir la foto o importar: ahora es un fallo de descarga con su mensaje.
- La foto del albarán se escribe de forma atómica: si el disco se llenaba a mitad, quedaba truncada y se
  reutilizaba en cada nueva subida de la misma foto.
- Un peso leído con miles de cifras daba un error 500 en la subida: ahora es «peso no leído».
- Una copia de la BD fallida (BD dañada, disco lleno) dejaba un fichero vacío con nombre de copia válida.
- La web mostraba las horas siempre en Europe/Madrid aunque `ZONA_HORARIA` fuera otra (el PDF y el bot sí la usaban).
- Un id con cifras no ASCII («²») o más grande de lo que cabe en SQLite, en un formulario, un filtro, el enlace del
  cargador o la ruta, daba un error 500; ahora se ignora o da 404.
- Se podía dar de alta un PIN con cifras no ASCII («²²²²») con el que luego no se podía entrar.
- Guardar un borrador con un cargador o un conductor que ya no existe daba un error 500; ahora repinta el
  formulario con el aviso.
- `/healthz` daba un 500 en texto plano (no el 503 `{"ok": false}`) si la carpeta de datos no se podía abrir.
- `configurar --telegram-usuario` cambiaba el usuario del bot ya configurado sin `--forzar`.
- «Añadir envío» copiaba a la línea nueva el aviso «leído con el modelo de respaldo» de la primera.
- En los avisos del bot, una línea con peso 0 y otra magnitud salía como «0 kg» (el PDF ponía la magnitud).
- Un peso con decimales que redondeaban a entero salía en el PDF con la coma colgando («24.500, kg»).
- Guardar un usuario con un vehículo habitual que no existe daba un error 500.
- `BASE_URL` con ruta (`https://deca.example.com/app`) se aceptaba aunque las rutas viven en la raíz: el QR
  apuntaba a una ruta que no existe y los POST sin `Sec-Fetch-Site` daban 403. Ahora no arranca y `configurar`
  lo rechaza.
- Un NIF de cargador o una matrícula que solo tenía separadores («---», « - ») se guardaba vacía.
- Si la purga no podía borrar un PDF (permisos, disco), la fila ya no lo apuntaba y el fichero se quedaba en disco
  para siempre; ahora la fila sigue apuntándolo y la purga lo reintenta al día siguiente.
- `telegram-webhook` decía «Telegram rechazó el webhook» también cuando la llamada ni llegaba (sin red).
- Los formularios de la web (y los temporales de sus fotos subidas) no se cerraban al acabar la petición.
- La imagen Docker no llevaba `LICENSE`, `NOTICE` ni `LICENSES/` (jsQR, Apache-2.0).
- Un peso «inf» (o que desborda a infinito) pasaba la validación del art. 6 y salía impreso en el PDF: ahora no
  se genera.

## 1.2.0 — 2026-12-10

### Cambiado
- Login: el límite de 20 PIN fallidos por usuario ya no se aplica desde un navegador donde ese usuario ya entró
  (cookie firmada de dispositivo). Quien conozca un nombre de usuario ya no impide a su dueño entrar desde su
  móvil; sigue el límite por usuario e IP.

### Añadido
- Aviso a oficina por Telegram (vigilancia, cada 5 min) cuando el login frena a un usuario por PIN fallidos desde
  varias IP.
- Auditoría de los cambios de fichas hechos en la web: altas, ediciones y bajas de cargadores, vehículos y usuarios; cambio de
  PIN por oficina; enlace del cargador; vinculación y desvinculación de Telegram. Con quién, cuándo, antes y
  después, sin secretos (ni hash del PIN, ni token del enlace, ni código de Telegram).

## 1.1.0 — 2026-12-10

### Cambiado
- Al emitir, el DeCA guarda una copia de la razón social, el NIF y el domicilio del cargador (esquema v12): editar
  la ficha ya no cambia lo que la app muestra ni exporta de un DeCA emitido. Los emitidos antes no se rellenan y
  siguen mostrando la ficha.
- Una tractora de la flota no se emite sin semirremolque (art. 6 g); un rígido o un vehículo fuera de la flota sí.
- `configurar` trata un `BASE_URL` local (el de `.env.example`) como pendiente: lo pregunta, `--base-url` lo cambia
  sin `--forzar` y, si se queda, avisa al terminar.

### Corregido
- Cerrar sesión borra también del móvil las copias de los DeCA de terceros que guarda el service worker.
- DeCA de terceros: el plazo total de 30 s de la descarga cuenta desde la conexión (un servidor que goteaba las
  cabeceras lo alargaba sin límite) y el texto del PDF se lee como mucho de 10 páginas y no empieza una página nueva pasados 5 s.
- Fotos: no se decodifica una imagen de más de 40 Mpx (un PNG de pocos KB podía ocupar más de 1,5 GB).
- `/v/` ya no remite a una versión posterior anulada ni llama «Vigente» a un DeCA entregado.
- La nota de horas del PDF dice la zona configurada (`ZONA_HORARIA`), no siempre la peninsular.
- `deploy.sh` copia la BD antes de actualizar el código (también con otro `DATA_DIR`) y, si algo falla después,
  explica cómo volver a la versión anterior.

### Tests
- Guardias de los invariantes de CLAUDE.md que no tenían test (`tests/test_guardias.py`).

## 1.0.0 — 2026-12-06 — primera versión pública

### Emisión del DeCA
- Formulario con los ocho datos del art. 6 de la Orden FOM/2861/2012; cargador contractual siempre de su
  ficha y transportista efectivo fijo por configuración (`EMPRESA_*`).
- PDF nativo (ReportLab) con texto seleccionable, metadatos `/CreationDate` y `/ModDate`, QR con la URL
  pública, ≤ 5 MB y sin la foto del albarán.
- URL pública única `/d/<uuid>.pdf` con descarga directa, servible por nginx desde disco; QR también en PNG.
- Numeración anual `AA-NNNNN`.
- Ciclo de vida `borrador → generado → en_ruta → entregado`, con `sustituido` y `anulado`; modificar crea
  una versión nueva con URL nueva y motivo; auditoría *append-only* y huella SHA-256 de cada PDF.
- Entrega automática y retirada de la URL a los `DIAS_ENTREGA_AUTOMATICA` días; conservación y purga a los
  `MESES_RETENCION` meses.
- Agrupación opcional: un DeCA por albarán o un DeCA por viaje con una línea por albarán (hasta 5 fotos).
- Un nº de albarán no puede estar en dos DeCA vivos.
- Página pública de verificación `/v/<uuid>`.

### Captura y lectura
- Foto del albarán desde el móvil con subida resistente a mala cobertura; lectura con un modelo de visión
  vía OpenRouter (`provider.zdr = true`), con confianza por campo y modelo de respaldo opcional.
- Revisión humana obligatoria con avisos de coherencia (pesos improbables, lugares nunca vistos) y
  sugerencias de origen y destino.
- Defaults por vehículo (remolque, cargador y destino habituales).
- Pistas propias del prompt (`EXTRACCION_PISTAS`) y regla de albaranes cuyo DeCA emite el cargador
  (`ALBARAN_DECA_PAPEL_REGEX`).
- Sin clave de OpenRouter, todo funciona a mano.

### Conductor y terceros
- Vista del conductor instalable como PWA, con el PDF y el QR en caché.
- Importación de DeCA emitidos por terceros (escáner de QR, foto, enlace o PDF): descarga con protección SSRF,
  copia privada, lectura de solo texto y validación determinista; se enseña el QR original. La descarga se
  conecta solo a las IP ya validadas (sin *DNS rebinding*).
- Ejemplar del cargador (art. 8) por enlace privado revocable.

### Integraciones opcionales
- Bot de Telegram: borrador desde una foto o un álbum, `/hoy`, `/pin`, avisos con cola y reintentos.
- `GET /api/viajes` (JSON `deca-portes/1`, token Bearer) para un programa de gestión.
- Alertas por Telegram (`vigilar`): lectura de fotos caída o reintentos, y tarea diaria o copia de la BD sin
  ejecutarse en 26 h (recordatorio cada 6 h mientras siga así).

### Operación
- Asistente `python -m deca configurar`: empresa (NIF con dígito de control), URL, claves con entrada oculta,
  secreto del webhook generado y primer usuario de oficina; no pisa lo ya configurado sin `--forzar`. Con
  Docker guarda en el volumen (`DECA_CONFIG=/data/deca.env`).
- Línea de comandos `python -m deca` (configurar, estado, migrate, serve, crear-usuario, tarea-diaria, backup,
  backup-externo cifrado, telegram-*, vigilar, releer-tercero) y `--version`.
- Imagen Docker y `docker-compose.yml` con proceso de tareas periódicas, logs con rotación y volúmenes 0750;
  ejemplos de systemd, nginx, cron y logrotate; restauración documentada para systemd y Docker.
- Copias de la BD con permisos 0600; tarea diaria y copia dejan latido (`estado` muestra la última de cada una).
- CI con las acciones fijadas por SHA, lint (ruff) y Dependabot.

### Seguridad
- CSP `default-src 'self'`, rechazo de POST de otro origen, sesiones revocables, PIN con scrypt.
- Freno de fuerza bruta en el login: 5 fallos por usuario e IP o 20 por usuario en 15 minutos (retardo, no
  bloqueo); `/start` del bot, 5 por chat y 50 en total por hora.
- `/healthz` solo responde `{"ok": true}`, o 503 si no puede leer la BD (ni versión ni configuración); acepta HEAD, igual que `/d/` y `/qr/`.
- `TELEGRAM_WEBHOOK_SECRET` y `DECA_EXPORT_TOKEN` exigen 32 caracteres o más (el secreto, además, solo los
  caracteres que admite Telegram); `DIAS_ENTREGA_AUTOMATICA` ≥ 7 y `MESES_RETENCION` ≥ 12 (suelos legales).
  Con un valor fuera de rango la app no arranca y dice qué variable falla.


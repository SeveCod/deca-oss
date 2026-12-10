# Cambios

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/); versiones según
[SemVer](https://semver.org/lang/es/).

## 1.2.0 — 2026-12-10

### Cambiado
- Login: el límite de 20 PIN fallidos por usuario ya no se aplica desde un navegador donde ese usuario ya entró
  (cookie firmada de dispositivo). Quien conozca un nombre de usuario ya no impide a su dueño entrar desde su
  móvil; sigue el límite por usuario e IP.

### Añadido
- Aviso a oficina por Telegram (vigilancia, cada 5 min) cuando el login frena a un usuario por PIN fallidos desde
  varias IP.
- Auditoría de los cambios de fichas: altas, ediciones y bajas de cargadores, vehículos y usuarios; cambio de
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
  cabeceras lo alargaba sin límite) y el texto del PDF se lee como mucho de 10 páginas y durante 5 s.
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


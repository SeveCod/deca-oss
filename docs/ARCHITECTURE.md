# Arquitectura

Una sola aplicación Python (FastAPI + Jinja2, HTML servido desde el servidor, sin SPA) con SQLite. Pensada
para un servidor pequeño y una empresa transportista: pocos cientos de DeCA al mes.

## Capas

De abajo arriba; cada una solo importa de las inferiores, con una excepción: `deca/extraccion/` es
infraestructura sin dominio (solo importa `config` y `numeros`) y la usa `deca/services/`.

1. **`deca/config.py`** (`Settings`, pydantic-settings), **`deca/tiempo.py`** (UTC en la BD con sufijo `Z`;
   `ZONA_HORARIA` solo al presentar) y **`deca/numeros.py`** (números a la española: «24.500,5»).
2. **`deca/db.py` + `deca/schema.sql`**: `sqlite3` de la biblioteca estándar, sin ORM. Migraciones por
   `PRAGMA user_version`: una BD nueva se crea con `schema.sql` completo; una existente aplica en orden las
   entradas de `MIGRACIONES`. La tabla `auditoria` es *append-only* por triggers. `deca/models.py`: modelos
   pydantic con `from_row`.
3. **`deca/services/`**: el dominio.
   - `decas.py`: máquina de estados, validación del art. 6, numeración, emisión y modificación.
   - `pdf.py` (ReportLab), `qr.py`, `publicacion.py` (archivo y copia pública), `numeracion.py`.
   - `captura.py`: de las fotos al borrador (lo usan la web y el bot).
   - `coherencia.py`: avisos en la revisión (pesos improbables, lugares nunca vistos).
   - `fichas.py`: cargadores, vehículos, usuarios, PIN.
   - `notificaciones.py` + `telegram.py`: cola de avisos y bot.
   - `terceros.py` + `validacion_terceros.py`: DeCA emitidos por otros.
   - `exportacion.py`: `GET /api/viajes`.
   - `tareas.py`: tarea diaria, purga y copias. `vigilancia.py`: alertas (app caída o con ráfaga de 5xx según su
     `/healthz`, lectura caída, tareas, copias o cola de Telegram paradas, login frenado) y latido a `HEARTBEAT_URL`.
4. **`deca/extraccion/`**: infraestructura sin dominio (solo importa `config` y `numeros`). `imagen.preparar_imagen`
   reduce la foto (≤ 2000 px, JPEG) → `openrouter.extraer_campos` pide un JSON con esquema estricto y
   `provider.zdr = true` (sin clave no hay red; un error devuelve un resultado vacío con el motivo) →
   `fusion.fusionar` combina las lecturas de varias fotos para los datos comunes del DeCA (cargador, fecha).
   El esquema **no pide NIF ni domicilio**: el cargador se elige siempre de su ficha.
5. **`deca/web/`**: `create_app(settings)` en `app.py`; rutas por fichero (`routes_auth`, `routes_fichas`,
   `routes_decas`, `routes_conductor`, `routes_publico`, `routes_telegram`, `routes_terceros`,
   `routes_api`). PWA mínima: `static/sw.js` guarda en caché el PDF y el QR del DeCA abierto.

`deca/__main__.py` es la línea de comandos (`python -m deca --help`).

## Ciclo de vida de un DeCA

```
borrador ──generar──▶ generado ──▶ en_ruta ──▶ entregado
    │                    │            │
    └──anular──▶ anulado ◀┴────────────┘
                         │
              modificar ─┴─▶ sustituido   (y una fila nueva en el mismo estado, versión + 1)
```

- **`borrador`**: editable. Nace de una o varias fotos (una línea de envío por albarán, hasta 5) o a mano.
- **`generar()`** es una transacción única: valida el art. 6 (y que ningún nº de albarán esté ya en otro DeCA
  vivo) → numera (`AA-NNNNN`, secuencia anual) → compone el PDF → lo archiva en `data/pdf/` y publica una
  copia en `data/public/<uuid>.pdf` → guarda su SHA-256 → cambia el estado. Si algo falla, no queda nada a medias.
- **Desde `generado` nada se edita en su sitio.** `modificar()` crea una fila nueva con el mismo `numero`,
  `version + 1`, un `uuid_url` nuevo y el motivo; la anterior pasa a `sustituido` y su URL pública se retira
  (responde 410 con «sustituido por vN»).
- **`entregado` no se marca a mano**: la tarea diaria (`decas.entregar_vencidos`) pasa a `entregado` los
  `generado`/`en_ruta` cuya fecha de creación (o de transporte, si es posterior) tiene `DIAS_ENTREGA_AUTOMATICA`
  días, y retira su URL pública en el acto.
- **`anulado`** deja rastro; nunca se borra.
- Estados finales: `entregado`, `sustituido`, `anulado`. A los `MESES_RETENCION` meses de finalizar se purgan
  PDF y fotos; las filas de `decas` y de `auditoria` se conservan.

Cada cambio de estado deja una fila en `auditoria` con usuario, fecha y datos antes/después. Los cambios de
fichas hechos en la web o por Telegram (altas, ediciones, bajas, PIN, enlace del cargador, Telegram) también, con `deca_id` NULL y una instantánea
sin secretos (`auditoria.instantanea_ficha`: ni hash del PIN, ni token del enlace, ni código de Telegram). Los usuarios que crean `crear-usuario` y `configurar` desde la
línea de comandos no dejan línea.

## Fotos y lectura

- Una foto = una línea de envío (origen, destino, naturaleza, peso, nº de albarán). Cargador y fecha son del
  DeCA entero y salen de fusionar todas las lecturas (gana la mayor confianza).
- Cada dato propuesto lleva su confianza; los defaults de la ficha del vehículo (remolque, cargador, destino
  habituales) se marcan como regla y nunca pisan lo que una persona eligió.
- La misma foto (SHA-256) no entra dos veces en un borrador. Si el bot añade fotos mientras alguien edita el
  formulario, al guardar se añaden al final y se vuelve al formulario sin generar.
- Antes de la lectura, la foto original se pasa por un lector de QR (zxing-cpp). Si un QR lleva a un PDF de un
  DeCA ya emitido por otro, se importa como tercero (abajo) y esa foto no entra en el borrador. Si el modelo ve
  un QR rotulado «DeCA» pero el lector no descifra ninguna URL en la foto, esa foto se descarta y se pide
  repetirla (o seguir sin comprobar el QR); el resto de fotos forma el borrador. Otros QR no cuentan.
- `ALBARAN_DECA_PAPEL_REGEX` permite declarar albaranes de un cargador que emite su propio DeCA: si su QR no
  da un PDF, vale el papel; no se emite DeCA propio para esa foto y se avisa al conductor.
- La foto nunca se incrusta en el PDF ni se escribe en los logs.

## DeCA de terceros

Tabla aparte `decas_terceros`, sin estados ni numeración (no los emitimos). `terceros.importar_desde_url` es el
flujo común del escáner del conductor, la API y el bot:

1. Solo `https://`; **protección SSRF**: se resuelve el host y solo se aceptan direcciones públicas globales
   (también IPv6 que encapsulan una IPv4), comprobado en cada redirección. La conexión va a esas IP ya
   validadas, sin volver a resolver el nombre (cierra el *DNS rebinding*); TLS verifica el certificado
   contra el nombre de la URL.
2. La respuesta tiene que empezar por `%PDF` y no pasar del tamaño máximo.
3. Copia privada en `data/terceros/` (nunca se sirve en público y no se modifica jamás).
4. Texto con pypdf → modelo de **solo texto** (`OPENROUTER_MODEL_TEXTO`) → `validacion_terceros.validar`,
   **determinista**: datos del art. 6, NIF del transportista igual a `EMPRESA_NIF`, matrículas de la flota,
   fecha. El modelo nunca decide si el documento es válido.

Al conductor se le enseña el **QR original** del tercero, no uno propio.

## Cola de avisos de Telegram

- `notificaciones.py` inserta una fila por chat destinatario (conductor, grupo de oficina, usuarios de oficina
  vinculados) **dentro de la transacción** de generar, modificar, anular o importar: si la transacción se
  deshace, no sale ningún aviso.
- `telegram.procesar_cola` envía desde `BackgroundTasks` (justo después de la petición) y desde la orden
  `telegram-cola` (cada minuto). Reserva atómica de cada fila, 5 intentos con espera creciente (1, 2, 4,
  8 min, o lo que pida un 429 con `retry_after`); después queda en `error`, visible en oficina.
- Los chats de oficina esperan `TELEGRAM_OFICINA_ESPERA_MIN` minutos sin avisos nuevos y reciben la tanda
  ordenada por fecha de transporte; el conductor, al instante.
- Ninguna ruta llama a Telegram directamente: siempre se encola. Telegram caído no bloquea un DeCA.
- Webhook: `POST /telegram/webhook/{secreto}` con la cabecera `X-Telegram-Bot-Api-Secret-Token`.

## Superficie pública

Sin sesión solo responden, además de `/login`, `/logout` (sin sesión solo borra la cookie) y los estáticos (`/static/`, `/manifest.webmanifest`, `/sw.js`):

| Ruta | Qué es |
| --- | --- |
| `GET /d/<uuid>.pdf` | El PDF del DeCA, directo, `application/pdf`, `Cache-Control: no-store`. En producción lo sirve nginx desde `data/public/`; la ruta de la app es el respaldo. |
| `GET /qr/<uuid>.png` | El QR como imagen. |
| `GET/POST /v/<uuid>` | Verificación: número, versión, vigencia y huella; permite subir un PDF y comparar su SHA-256 con el emitido. |
| `GET /c/<token>` y `/c/<token>/<id>.pdf` | Ejemplar del cargador (art. 8): sus DeCA archivados mientras dure la conservación. El token (32 caracteres aleatorios) lo crea, renueva o revoca oficina. |
| `GET /healthz` | `{"ok": true}` si la app responde y lee la BD; 503 `{"ok": false}` si no. Nada más (la versión y el estado, con `python -m deca estado`). |
| `POST /telegram/webhook/<secreto>` | Webhook del bot (404 si está desactivado). |
| `GET /api/viajes` | Exportación con token Bearer (404 sin `DECA_EXPORT_TOKEN`). Bloquéala en el proxy público. |

## Seguridad

- **Sesiones:** cookie firmada con `itsdangerous` (`SECRET_KEY`), `HttpOnly`, `SameSite=Lax` y `Secure` si
  `BASE_URL` es https. Cada usuario tiene una `sesion_version` que va en la cookie: cerrar sesión o cambiar el
  PIN la sube y caduca todas las cookies anteriores. Con la clave de ejemplo (o sin clave) la app genera una aleatoria en `DATA_DIR/secret_key` y usa esa.
- **PIN:** de 4 a 12 cifras, guardado con `hashlib.scrypt`. **Freno, no bloqueo**: 5 fallos por usuario e IP o
  20 por usuario en 15 minutos (`deca/limite.py`, en memoria; el intento se reserva antes de comprobar el PIN)
  y, además, `limit_req` en el proxy. El límite por usuario no se aplica desde un navegador donde ese usuario ya
  entró (cookie firmada `deca_dispositivo`); cuando salta, queda en `auditoria` (`login_frenado`) y la
  vigilancia avisa a oficina. Un usuario con Telegram vinculado puede pedir un PIN nuevo con `/pin`.
- **Roles:** `oficina` (todo) y `conductor` (sus DeCA, captura y escáner).
- **CSP** `default-src 'self'` en las respuestas de la app (salvo el 403 de otro origen, en texto plano): ni `<script>` ni `style=` en línea en las
  plantillas. Los PDF públicos que sirve nginx (`deploy/nginx-deca.conf`) llevan además
  `Content-Security-Policy: default-src 'none'; sandbox`; la app no la pone por sí sola.
- **Origen:** un POST con `Sec-Fetch-Site` distinto de `same-origin`/`none` recibe 403; sin esa cabecera, uno con un
  `Origin` distinto de `BASE_URL` (los subdominios del mismo dominio son *same-site* y `SameSite=Lax` no basta). Exento el webhook.
- **Secretos en la ruta** (webhook, enlace del cargador): la app los tapa en su log de acceso y el vhost de
  ejemplo no los registra.
- **SSRF** en la importación de terceros (arriba). **URLs públicas** con UUIDv4 (122 bits aleatorios), sin
  listado de directorio.
- **Integridad:** SHA-256 de cada PDF en la BD; la descarga del PDF archivado comprueba la huella (409 si no
  coincide). Auditoría *append-only*.

## Invariantes legales protegidos por tests

El PDF lleva los ocho datos del art. 6 con «Cargador contractual» y «Transportista efectivo» rotulados; texto
seleccionable; `/CreationDate` y `/ModDate`; la única imagen es el QR (la foto jamás se incrusta); ≤ 5 MB; sin
un dato obligatorio no hay PDF, ni con texto que la fuente del PDF (Helvetica, cp1252) no puede escribir: saldría «■»
y el dato dejaría de ser fiel. Ver [LEGAL.md](LEGAL.md).

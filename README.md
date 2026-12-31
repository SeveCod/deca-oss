# DeCA

Aplicación web de código abierto para que una empresa de transporte emita el **DeCA** (documento
electrónico de control administrativo) de sus servicios de transporte de mercancías por carretera, con
el formato que exige la normativa española desde el 5 de octubre de 2026.

> **Aviso legal.** Este software no es asesoramiento jurídico. Resume y aplica la normativa tal como la
> entendieron sus autores; compruebe la normativa vigente y, ante la duda, consulte con su asesor o con
> el Ministerio de Transportes. Se distribuye sin garantía (ver [LICENSE](LICENSE)).

## Qué problema resuelve

Desde el 5 de octubre de 2026 el documento de control del transporte público de mercancías por carretera
solo es válido en formato electrónico (Ley 9/2025, DT 8ª). Sus datos mínimos están en el art. 6 de la
Orden FOM/2861/2012 y los requisitos técnicos (PDF nativo con QR, URL pública HTTPS de descarga directa,
conservación, modificaciones, agrupación) en la Resolución de la DGTCF de 5 de junio de 2026.

DeCA está pensada para el **transportista efectivo** que quiere emitir sus propios documentos sin depender
de una plataforma de pago: una sola empresa transportista por instalación, varios cargadores, oficina y
conductores. Cómo cubre cada requisito: [docs/LEGAL.md](docs/LEGAL.md).

## Cómo funciona

1. El conductor (o la oficina) hace una **foto del albarán** con el móvil; hasta 5 fotos (una por albarán) por DeCA.
   Las líneas que se añaden a mano en el formulario no tienen ese tope.
2. Un modelo de visión, vía [OpenRouter](https://openrouter.ai), **propone** origen, destino, naturaleza,
   peso, nº de albarán, fecha y cargador, cada dato con su nivel de confianza.
3. Una persona **revisa y confirma** el formulario. El cargador contractual se elige siempre de su ficha,
   nunca se toma de la foto. Sin un dato obligatorio del art. 6 no se puede generar.
4. Al generar, la app compone un **PDF nativo** (texto seleccionable, sin la foto, con metadatos de fecha y
   el QR dentro), lo numera (`AA-NNNNN`) y lo publica en una **URL única**
   `https://<tu-dominio>/d/<uuid>.pdf` que descarga el PDF directamente, sin login ni página intermedia.
5. El conductor lleva el QR y el PDF en el móvil; en una inspección, el agente escanea el QR y descarga el PDF.

Desde que se genera, un DeCA no se edita: **modificar** crea una versión nueva con otra URL y deja la
anterior como «sustituido». La tarea diaria lo da por entregado a los `DIAS_ENTREGA_AUTOMATICA` días
(10 por defecto), retira su URL pública y lo conserva 13 meses.

Sin clave de OpenRouter la app funciona igual: la foto queda como prueba y los datos se rellenan a mano.

## Funciones

- **Oficina y conductores** con usuario y PIN; vista del conductor para el móvil, instalable como **PWA**,
  con el PDF y el QR en caché para enseñarlos sin cobertura.
- **Fichas** de cargadores, vehículos (con remolque, cargador y destino habituales) y usuarios.
- **Agrupación opcional**: un DeCA por albarán o uno por viaje con un movimiento por albarán.
- **Versiones y anulación** con auditoría append-only y huella SHA-256 de cada PDF; página pública de
  verificación `/v/<uuid>` (¿este PDF es el emitido?).
- **Bot de Telegram (opcional)**: mandar la foto al bot crea el borrador; avisos con PDF y QR al generar,
  modificar o anular, con cola y reintentos.
- **DeCA de terceros**: cuando el DeCA lo emite otro (cargador o consignatario), el conductor escanea su QR
  o manda la foto o el enlace; la app guarda una copia privada, la valida y le enseña el QR original.
- **Ejemplar del cargador** (art. 8): enlace privado por cargador para descargar sus DeCA archivados.
- **Exportación opcional** `GET /api/viajes` (JSON, token Bearer) para un programa de gestión propio.
- **Copias**: copia diaria de la BD y copia completa cifrada diaria (BD, PDF y fotos) con un certificado X.509
  para llevarla fuera; `republicar` rehace las URL públicas tras restaurarla.
- **Alertas**: `vigilar` avisa por Telegram de fallos (app caída o con una ráfaga de errores, lectura, tareas,
  copias o cola de avisos paradas) y manda un latido a un monitor externo (`HEARTBEAT_URL`) mientras todo va bien.

## Arranque rápido con Docker

```bash
git clone <url-de-este-repositorio> deca && cd deca
docker compose up -d --build
docker compose exec app python -m deca configurar   # asistente: empresa, URL, claves y usuario de oficina
docker compose restart
curl http://127.0.0.1:8010/healthz
```

El asistente pregunta la razón social, el NIF/CIF (comprueba el dígito de control) y el domicilio del
transportista, la URL pública, el nombre de la app, la clave de OpenRouter y el bot de Telegram (opcionales,
con entrada oculta) y el PIN del primer usuario de oficina. Guarda la configuración en el volumen
(`/data/deca.env`, permisos 600) y no cambia un valor ya configurado sin `--forzar`. La clave de sesión no se
pide: la app genera una propia. Sin terminal (CI, scripts) acepta opciones: `python -m deca configurar --help`.

Abre `http://127.0.0.1:8010` y entra con el usuario `oficina`. La app solo escucha en `127.0.0.1`: para que la usen
los conductores y la inspección hace falta un proxy inverso con HTTPS delante (nginx, Caddy…). Compose
arranca también un proceso `tareas` con la cola de Telegram, la tarea diaria y la copia de la BD.
Guía completa (Docker y systemd + nginx, Telegram, copias): [docs/INSTALL.md](docs/INSTALL.md).

## Arranque en local con `uv`

Requiere Python 3.12 y [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run python -m deca configurar     # escribe ./.env, migra la BD y crea el usuario de oficina
uv run python -m deca serve          # http://127.0.0.1:8010  (--reload para desarrollo)
uv run pytest                        # suite completa sin red (los e2e del navegador, aparte: tests/e2e)
```

Otras órdenes: `python -m deca --help` (tarea diaria, copias, Telegram, vigilancia…).

## Configuración

Todo se configura por variables de entorno o `.env`. Las principales:

| Variable | Para qué |
| --- | --- |
| `SECRET_KEY` | Firma de las cookies de sesión. Si no pones una propia, la app genera una aleatoria en `DATA_DIR/secret_key`. |
| `BASE_URL` | Origen público exacto (`https://deca.example.com`): va en el QR y se compara con el `Origin` de cada POST. |
| `DATA_DIR` | Carpeta de datos (SQLite, PDF, fotos). |
| `EMPRESA_RAZON_SOCIAL`, `EMPRESA_NIF`, `EMPRESA_DOMICILIO` | Transportista efectivo que sale en todos los PDF. |
| `APP_NOMBRE` | Nombre de la app en la interfaz. |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | Lectura de la foto (opcional). |
| `EXTRACCION_PISTAS` | Pistas propias de tus albaranes para el prompt de visión. |
| `ALBARAN_DECA_PAPEL_REGEX` | Albaranes de un cargador que ya emite su propio DeCA: no se emite otro. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` | Bot de Telegram (opcional). |
| `DECA_EXPORT_TOKEN` | Activa `GET /api/viajes` (opcional). |
| `DIAS_ENTREGA_AUTOMATICA`, `MESES_RETENCION` | Plazos de retirada de la URL (10 días) y conservación (13 meses). |

Lista completa con valores por defecto: [docs/CONFIGURACION.md](docs/CONFIGURACION.md).

## OpenRouter: coste y privacidad

- **Coste:** cada foto es una llamada a un modelo con visión. El precio depende del modelo elegido
  (`OPENROUTER_MODEL`); consúltalo en la [página de modelos de OpenRouter](https://openrouter.ai/models)
  y pon un límite de gasto en tu cuenta. La orden `vigilar` avisa por Telegram si la lectura falla en bloque.
- **Privacidad:** las peticiones se envían con `provider.zdr = true`, de modo que OpenRouter solo las
  enruta a proveedores con
  [retención cero de datos](https://openrouter.ai/docs/features/zdr). La foto se reduce (≤ 2000 px)
  antes de enviarla, no se escribe en los logs y **nunca se incrusta en el PDF**.
- **RGPD:** las fotos de albaranes contienen datos de terceros (clientes, a veces personas físicas).
  Quien instala la app es responsable del tratamiento: regístrelo, firme el contrato de encargado con su
  proveedor de servidor y con OpenRouter si lo usa, y limite el acceso. La app conserva fotos y PDF
  `MESES_RETENCION` meses (13) y después los purga.

## Documentación

- [docs/INSTALL.md](docs/INSTALL.md): instalación con Docker o con systemd + nginx, Telegram, copias.
- [docs/CONFIGURACION.md](docs/CONFIGURACION.md): todas las variables.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): capas, ciclo de vida, cola de avisos, seguridad.
- [docs/LEGAL.md](docs/LEGAL.md): marco normativo y cómo lo cubre la app.
- [SECURITY.md](SECURITY.md): cómo informar de vulnerabilidades y limitaciones conocidas.

## Contribuir

Las contribuciones son bienvenidas: lee [CONTRIBUTING.md](CONTRIBUTING.md). Los cambios se anotan en
[CHANGELOG.md](CHANGELOG.md).

## Licencia

[GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only). Si ofreces la app
modificada a otros a través de la red, tienes que ofrecerles también su código fuente. Los componentes de
terceros y sus licencias están en [NOTICE](NOTICE).

## In English

DeCA is an open-source web app for Spanish road haulage companies to issue the *DeCA* (electronic
administrative control document), mandatory in digital form since 5 October 2026 (Orden FOM/2861/2012
art. 6; DGTCF Resolution of 5 June 2026). A driver photographs the delivery note, a vision model via
OpenRouter proposes the fields, a person reviews them, and the app renders a native PDF with a QR code
served at a public HTTPS URL for the driver and roadside inspection. It includes a driver PWA, an optional
Telegram bot, import of DeCA issued by third parties, a shipper copy link and an optional JSON export.
FastAPI + SQLite, Docker or systemd + nginx. The UI and docs are in Spanish because the regulation is.
Not legal advice. Licensed under AGPL-3.0-only.

# Marco legal y cómo lo cubre la app

> **Esto no es asesoramiento jurídico.** Es un resumen de la normativa tal como la entendieron los autores
> del software al escribirlo, y de cómo la aplica la app. La normativa cambia y su interpretación también:
> compruebe la versión vigente en el BOE y, ante la duda, consulte con su asesor o con el Ministerio de
> Transportes. Quien emite el DeCA es responsable de su contenido.

## Normas

Desde el 5 de octubre de 2026 el documento de control del transporte público de mercancías por carretera
solo es válido en formato electrónico.

| Norma | Qué fija |
| --- | --- |
| [Ley 9/2025 de Movilidad Sostenible, DT 8ª](https://www.boe.es/buscar/doc.php?id=BOE-A-2025-24545) | Documento de control necesariamente digital desde el 5 de octubre de 2026. |
| [Orden FOM/2861/2012](https://www.boe.es/buscar/act.php?id=BOE-A-2013-154), arts. 2–9 | Exenciones (art. 2), un documento por envío (arts. 1 y 3), obligados (art. 4), libre formato (art. 5), datos mínimos (art. 6), responsabilidades (art. 7), dos ejemplares (art. 8), conservación de un año (art. 9). |
| [Orden TRM/282/2026](https://www.boe.es/buscar/doc.php?id=BOE-A-2026-7128) | Reparto de responsabilidad: el cargador responde de los datos a–d y h; el transportista, de e, f, g y h. |
| [Resolución de la DGTCF de 5 de junio de 2026](https://www.boe.es/diario_boe/txt.php?id=BOE-A-2026-12784) | Requisitos técnicos: sistema, PDF, QR, URL, modificaciones, agrupación y copia del conductor. |
| [ROTT (RD 1211/1990), art. 222](https://www.boe.es/buscar/act.php?id=BOE-A-1990-24442#a222) | Obligación de llevar a bordo el documento de control. |
| RGPD y LOPDGDD | Tratamiento de datos de conductores, clientes y destinatarios. |

Más información oficial: [Ministerio de Transportes, DeCA](https://www.transportes.gob.es/transporte-terrestre/profesionales-transporte/servicios-transportista/documento-electronico-control-administrativo-deca)
y sus [preguntas frecuentes](https://www.transportes.gob.es/transporte-terrestre/profesionales-transporte/servicios-transportista/documento-electronico-control-administrativo-deca/preguntas-frecuentes-faq-deca).

**Fuera del alcance de la app:** transporte internacional (usa CMR), firma electrónica (no es obligatoria; lo
sería si el DeCA se usara también como contrato, apartado Cuarto de la Resolución), facturación e
integración eFTI.

## Los ocho datos del art. 6

Cada DeCA identifica de forma expresa y diferenciada al **cargador contractual** y al **transportista
efectivo**. El PDF los rotula así.

| Art. 6 | Dato | En la app |
| --- | --- | --- |
| a | Cargador contractual: nombre o razón social, NIF y domicilio | Se elige siempre de la ficha del cargador (quien contrata y paga el porte, no necesariamente el remitente); nunca se toma el NIF de la foto. |
| b | Transportista efectivo: razón social y NIF | Fijo para la instalación: `EMPRESA_RAZON_SOCIAL`, `EMPRESA_NIF` y, si se pone, `EMPRESA_DOMICILIO` (la norma no lo pide: vacío vale; el asistente lo pregunta porque lo normal es ponerlo, y `PENDIENTE` impide emitir porque es que no se ha configurado). |
| c | Lugar de origen y de destino | De la foto, confirmado por una persona; uno por línea de envío. |
| d | Naturaleza y peso de la mercancía (u otra magnitud si el peso exacto es difícil) | De la foto, confirmado; uno por línea. Basta el nombre genérico del producto. |
| e | Autorización especial de circulación, si aplica | Ficha del vehículo. |
| f | Fecha de realización del transporte | Por defecto el día; editable. |
| g | Matrícula (en conjunto articulado, tractora y semirremolque) | Selector de vehículos, con el remolque habitual de la tractora precargado. Si la matrícula es de una tractora de la flota, sin semirremolque no se genera; un rígido o un vehículo fuera de la flota puede ir sin él. |
| h | Observaciones o reservas, si las piden las partes | Campo libre opcional. |

Sin un dato obligatorio la app no genera el PDF. Además añade un número de documento propio (`AA-NNNNN`), la
fecha y hora de creación y de cada modificación, y el QR con la URL.

## Requisitos técnicos de la Resolución de 5 de junio de 2026

| Apartado | Requisito | Cómo lo cumple la app |
| --- | --- | --- |
| 1º.2 | Generar el fichero antes del inicio efectivo del servicio y registrar fecha y hora de creación y de cada modificación | El DeCA tiene que estar `generado` antes de salir; cada cambio queda en una auditoría *append-only* con sello de tiempo (UTC). |
| 1º.3 | Repositorio que garantice la descarga en inspecciones, en un dominio libre | La instalación usa su propio dominio; nginx sirve los PDF desde disco aunque la app esté caída. |
| 1º.4 y 3º | URL única por fichero, HTTPS con TLS 1.2 o superior | `https://<dominio>/d/<UUIDv4>.pdf`; el vhost de ejemplo solo admite TLS 1.2 y 1.3. |
| 3º.3–4 | La URL descarga directamente el PDF: sin login, botones ni página intermedia | Respuesta 200 con `application/pdf`; nada de HTML. |
| 3º.2 | Puede llevar token o caducidad, pero no caducar antes de acabar el servicio | El UUID aleatorio hace de token; la URL no caduca mientras el DeCA está vivo. |
| 3º.5 | Se puede desactivar 7 días naturales tras finalizar el servicio | La tarea diaria da el DeCA por entregado y retira su URL a los `DIAS_ENTREGA_AUTOMATICA` días (10 por defecto) de su creación o de su fecha de transporte, si es posterior. El PDF se conserva en el archivo. |
| 2º.1 | PDF de 5 MB como máximo, con fecha de creación y de modificación en los metadatos | `/CreationDate` y `/ModDate`; control de tamaño antes de publicar. |
| 2º.2 | PDF nativo digital generado desde datos estructurados, nunca escaneado | El PDF se compone con texto (seleccionable); la foto del albarán nunca se incrusta. |
| 2º.3 | QR dentro del propio PDF con la URL; opcionalmente aparte | QR en el PDF y como PNG en `/qr/<uuid>.png`. |
| 2º.4 y art. 9 | Conservación mínima de un año; si lo genera uno, el otro debe poder descargarlo | Archivo durante `MESES_RETENCION` meses (13) tras finalizar, copias cifradas y enlace privado del cargador (`/c/<token>`). |
| 5º | Modificación: mismo PDF con los datos antiguos tachados y el motivo, o PDF nuevo conservando el original | Siempre PDF nuevo (versión + 1, URL nueva, motivo); el anterior queda `sustituido` y conservado. |
| 6º | Agrupar envíos de un mismo cargador y transportista, con origen, destino, naturaleza y peso de cada uno | **Agrupar es potestativo.** La app permite las dos formas: un DeCA por albarán o un DeCA por viaje con una línea por albarán (origen, destino, naturaleza, peso y nº de albarán propios de cada línea, nunca el total del camión). |
| 7º | Copia al conductor antes de salir, en el móvil o en papel, siempre con el QR; las anotaciones a mano no valen | Vista del conductor con el QR grande y el PDF, en caché para verlos sin cobertura; se puede imprimir. Un cambio en ruta se hace con «Modificar» (versión nueva), nunca a mano. |

En una inspección el conductor enseña el PDF con el QR, o solo el QR; el agente lo escanea y descarga el PDF.

## DeCA emitidos por otros

El DeCA puede generarlo cualquiera de las partes, y la otra debe poder descargarlo (apartado 2º.4). Cuando lo
genera otra parte (por ejemplo, el cargador) con tu empresa como transportista efectivo, la app permite
guardarlo: el conductor escanea su QR (o manda la foto, el enlace o el PDF), la app descarga una copia privada
que nunca modifica, comprueba sus datos (art. 6, tu NIF como transportista, matrículas de tu flota, fecha) y le
enseña el QR original. Con `ALBARAN_DECA_PAPEL_REGEX` puedes declarar los albaranes de un cargador que emite su
propio DeCA, para que la app no genere otro para esas fotos. Qué parte genera el DeCA de cada servicio lo
deciden las partes; la app no lo decide por ti.

## Datos personales (RGPD)

La app trata datos de conductores (usuario, nombre, chat de Telegram si se vincula), de cargadores y, en las
fotos de los albaranes, de destinatarios que pueden ser personas físicas. Quien la instala es el responsable
del tratamiento:

- Inclúyalo en su registro de actividades de tratamiento.
- Firme el contrato de encargado con su proveedor de servidor y, si usa la lectura de fotos, con OpenRouter
  (la app envía las peticiones con retención cero, `provider.zdr = true`; ver
  [Zero Data Retention](https://openrouter.ai/docs/features/zdr)).
- La app conserva fotos y PDF `MESES_RETENCION` meses tras finalizar el DeCA y después los purga; las fotos
  no se publican nunca.
- La purga borra ficheros (fotos, PDF, copias de DeCA de terceros) y las líneas de envío de los DeCA purgados.
  **No borra** la tabla `auditoria` (append-only: es la prueba de qué se emitió, cambió o anuló y cuándo, y
  guarda los datos de cada versión, origen y destino incluidos), las filas de `decas` y `decas_terceros` (sin
  su PDF) ni el texto de los avisos ya enviados (`notificaciones.datos_json`). Si su análisis RGPD exige
  borrarlos, hágalo fuera de la app y con una copia previa.
- Los borradores que nunca se generan no se purgan solos (no hay DeCA finalizado del que contar): sus fotos y
  su lectura se quedan hasta que oficina los anula; anulados, se purgan como los demás a los
  `MESES_RETENCION` meses. Las fotos rechazadas por QR ilegible se borran a los 14 días. Las copias de la BD
  conservan 30 días lo que ya se purgó del original.

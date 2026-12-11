# CLAUDE.md

Guía para agentes de código (Claude Code u otros) que trabajen en este repositorio. Las personas tienen lo
mismo, con más detalle, en [CONTRIBUTING.md](CONTRIBUTING.md).

## Qué es

App web que emite el DeCA (documento electrónico de control administrativo del transporte de mercancías por
carretera, obligatorio en formato digital en España desde el 5-10-2026): foto del albarán → lectura con un
modelo de visión (OpenRouter, opcional) → revisión humana → PDF nativo con QR → URL pública de descarga
directa. FastAPI + Jinja2 + SQLite, Python 3.12, sin ORM ni SPA.

- **Fuente de verdad legal:** [docs/LEGAL.md](docs/LEGAL.md). Si el código y la norma discrepan, manda la norma.
- **Arquitectura, capas y ciclo de vida:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Léelo antes de tocar
  `deca/services/decas.py`, el PDF o la extracción.
- **Configuración:** [docs/CONFIGURACION.md](docs/CONFIGURACION.md); la fuente es `Settings` en `deca/config.py`.
- **Instalación y actualización:** [docs/INSTALL.md](docs/INSTALL.md) (Docker Compose o systemd +
  `deploy/deploy.sh`).

## Comandos

```bash
uv sync                                        # .venv con Python 3.12
uv run pytest                                  # suite completa, sin red (los e2e: DECA_E2E=1, ver tests/e2e)
uv run pytest tests/test_generar.py -k modificar
uvx ruff@0.17.6 check .                        # lint (reglas en pyproject.toml; la CI usa esta versión)
uv run mypy deca                               # tipos (la CI lo exige)
uv run python -m deca configurar               # asistente: empresa, URL, claves, usuario de oficina
uv run python -m deca serve --reload           # http://127.0.0.1:8010
uv run python -m deca estado                   # versión y configuración efectiva, sin secretos
uv export --no-dev --no-emit-project -o requirements.txt   # tras cambiar dependencias
```

## Reglas que no se negocian

- **Invariantes legales** (los protegen los tests): el PDF lleva los datos del art. 6 con «Cargador
  contractual» y «Transportista efectivo» rotulados, texto seleccionable, `/CreationDate` y `/ModDate`, ≤ 5 MB
  y la única imagen es el QR (la foto del albarán jamás se incrusta). Sin un dato obligatorio no hay PDF.
- **Desde `generado`, un DeCA no se edita**: `modificar()` crea una versión nueva con URL nueva y deja la
  anterior en `sustituido`. La tabla `auditoria` es append-only (triggers).
- **Lo público sin sesión** es solo `/d/<uuid>.pdf`, `/qr/<uuid>.png`, `/v/<uuid>`, `/c/<token>`, `/healthz`,
  `/login`, `/logout` (sin sesión solo borra la cookie), el webhook de Telegram (con su secreto), `/api/viajes` (con token Bearer) y los estáticos (`/static/`, el manifiesto y `sw.js` de la PWA). Cualquier
  ruta nueva exige sesión y rol.
- **Seguridad:** CSP `default-src 'self'` (nada de `<script>` ni `style=` en línea en las plantillas); los POST
  de otro origen dan 403; la descarga de DeCA de terceros pasa por `terceros.comprobar_url` y el cliente con IP
  fijada (`terceros._cliente`), nunca por un `httpx.get` suelto.
- **Privacidad:** la foto del albarán, las claves y los PIN no se escriben nunca en logs. En tests y docs, solo
  datos inventados (`Transportes Ejemplo S.L.`, `B00000000`, `deca.example.com`, matrículas `0000AAA`).
- **Llamadas a Telegram:** nunca directas desde una ruta web; se encolan en `notificaciones` dentro de la
  transacción y las envían `telegram.procesar_cola_en_segundo_plano` tras la respuesta (`BackgroundTasks`) y `telegram-cola`.

## Convenciones

- Dominio legal en castellano (`cargador`, `envio`, `deca`, `en_ruta`, `sustituido`); el resto de
  identificadores, en inglés. Prosa, comentarios e interfaz, en castellano. Commits, en inglés.
- Type hints completos, `pathlib`, `logging` (`deca.<modulo>`), nunca `print` (salvo la salida de `estado` y las preguntas del asistente `configurar`, que van a la terminal).
- Capas: cada una importa solo de las inferiores; `deca/extraccion/` es infraestructura sin dominio (solo
  importa `config` y `numeros`) y la usa `deca/services/`.
- Esquema: columna nueva = entrada en `MIGRACIONES` (`deca/db.py`) **y** en `deca/schema.sql`, subiendo
  `VERSION_ESQUEMA`.
- Ajuste nuevo = campo en `Settings` con valor por defecto seguro, documentado en `docs/CONFIGURACION.md` (lo
  exige un test) y, si un operador lo tocaría, comentado en el fichero de ejemplo de entorno.

## Tests

- Sin red: HTTP simulado con `respx`. La suite pasa igual sin claves y con claves falsas en el entorno (un
  fixture autouse la aísla del entorno de quien la ejecuta).
- Las fixtures web están en `tests/conftest_web.py` y se importan explícitamente
  (`from conftest_web import client, login`).
- Un arreglo lleva un test que falla sin él; compruébalo revirtiendo el arreglo.
- No dependas de la fecha de hoy: fija fechas o pasa un `ahora` controlado.

# Cómo contribuir

¡Gracias por querer mejorar DeCA! Issues y *pull requests* son bienvenidos, en castellano o en inglés.

## Antes de empezar

- Para algo más que un arreglo pequeño, abre primero una *issue* y cuéntalo: así evitamos trabajo en paralelo.
- Las vulnerabilidades no van en *issues*: ver [SECURITY.md](SECURITY.md).
- Si el cambio toca el ciclo de vida del DeCA, el PDF o la validación del art. 6, explica en la PR qué
  requisito legal cubre o cómo lo afecta ([docs/LEGAL.md](docs/LEGAL.md)). Si el código y la norma
  discrepan, manda la norma.

## Entorno

```bash
uv sync                          # Python 3.12 + dependencias de desarrollo en .venv
uv run pytest                    # suite completa salvo los e2e del navegador (opt-in, abajo)
DECA_E2E=1 uv run --with playwright pytest tests/e2e -q   # e2e: service worker y red lenta, con Chromium
uv run pytest tests/test_generar.py -q
uv run pytest -k "modificar" -q
uvx ruff@0.17.6 check .          # lint; misma versión que la CI, reglas en pyproject.toml
uv run mypy deca                 # tipos; configuración en pyproject.toml
uv run python -m deca serve --reload
```

Si cambias dependencias, regenera `requirements.txt` (lo usan Docker y la instalación con pip):

```bash
uv export --no-dev --no-emit-project -o requirements.txt
```

Los PR de Dependabot de Python (`.github/dependabot.yml`, ecosistema `uv`) solo tocan `uv.lock`: la CI sale en
rojo hasta que se añade ese mismo `requirements.txt` regenerado al PR. Los de `github-actions` y `docker` no lo
necesitan.

## Convenciones

- **Idioma:** el dominio legal va en castellano (`cargador`, `envio`, `deca`, `en_ruta`, `sustituido`); el
  resto de identificadores, en inglés. Prosa, comentarios y textos de la interfaz, en castellano. Mensajes
  de commit, en inglés.
- **Python 3.12** con *type hints* completos, `pathlib` y `logging` (`deca.<modulo>`); nunca `print` (salvo la salida de
  `estado` y las preguntas del asistente `configurar`).
- **Capas:** cada capa solo importa de las inferiores ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).
  `deca/extraccion/` no conoce el dominio.
- **Esquema de la BD:** una columna nueva va en `deca/schema.sql` **y** como entrada en `MIGRACIONES` de
  `deca/db.py`, subiendo `VERSION_ESQUEMA`.
- **Configuración:** todo ajuste nuevo es un campo de `deca/config.py` con un valor por defecto seguro, y se
  documenta en [docs/CONFIGURACION.md](docs/CONFIGURACION.md) (lo exige un test) y, si un operador lo tocaría,
  en `.env.example`.
- **Plantillas:** nada de `<script>` ni `style=` en línea (la CSP es `default-src 'self'`).
- **Privacidad:** la foto del albarán, las claves y los secretos no se escriben nunca en los logs.
- **Datos de ejemplo:** en tests y documentación, solo datos inventados (`Transportes Ejemplo S.L.`,
  `B00000000`, `deca.example.com`, matrículas `0000AAA`). Nunca datos reales de clientes, personas ni
  matrículas.

## Tests

- La suite **no usa la red**: las llamadas HTTP (OpenRouter, Telegram, descargas de terceros) se simulan
  con [`respx`](https://lundberg.github.io/respx/). Un test que necesite red real está mal.
- Tests reales, no invariantes falsos: metadatos del PDF con `pypdf`, texto con `extract_text()`.
- Si un test dice «siempre», que pruebe los casos límite, no solo un ejemplo cómodo.
- Las fixtures web viven en `tests/conftest_web.py` y se importan explícitamente
  (`from conftest_web import client, login`).
- No dependas de la fecha de hoy: fija las fechas o derívalas de un `ahora` controlado.

Una PR tiene que pasar `uv run pytest`, `uvx ruff@0.17.6 check .` y `uv run mypy deca` en verde (lo comprueba el CI).

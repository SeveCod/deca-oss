# Auditoría de publicación open source — deca-oss

Rama `audit/oss-2026-12` en el worktree `deca-oss-audit` (fuera del checkout principal: el hook `SessionEnd`
`sync-push.sh` hace `add -A` + commit + push de la rama del checkout principal al cerrar sesión). Base: `e93e667`.
Ruta asumida para `[RUTA DEL REPO]`: este repositorio.

## Fase 0 — línea base (2026-12-10)

| Medida | Comando | Resultado |
|---|---|---|
| Tests (1.ª) | `uv run pytest -q` | exit 0 |
| Tests (2.ª) | `uv run pytest -q` | exit 0 |
| Recuento | `uv run pytest -o addopts= -q` | 850 passed, 2 warnings (DeprecationWarning de dependencias) |
| Lint local | `uvx ruff@0.17.6 check .` | All checks passed |
| Lint en CI (main, run 48568515735) | idem | **2 errores** (E501, E402) en `.claude/alfred-continuity.py`; en local no salen porque el gitignore global excluye `.claude/` (`--no-respect-gitignore` → 2 errores) |
| Type checker | — | el proyecto no tiene; criterio 2 sin esa parte |
| Vulnerabilidades | `uvx pip-audit -r requirements.txt --disable-pip --no-deps` | No known vulnerabilities found |
| Secretos (historia, 33 commits) | `gitleaks git` (Docker) | 1 hit: `deca/auth.py:90` (a864c59) `generic-api-key` sobre `token, max_age=` → falso positivo |
| Datos de entorno en historia | `git log --all -p \| grep` | una ruta local de usuario en `.claude/alfred-continuity.py` (e93e667); el hostname de la máquina en mensajes de commit auto-sync; un email personal como autor de 4 commits |
| Licencias de dependencias | `uvx pip-licenses` | MIT, BSD, Apache-2.0, PSF, MPL-2.0 (certifi), MIT-CMU; ninguna incompatible con AGPL-3.0-only. `qrcode` marca «Other/Proprietary» en classifiers (es BSD) |
| Instalación desde clon limpio (uv) | `git clone` → `uv sync` → `configurar --no-interactivo` → `serve` | `/healthz` 200, `/login` 200 |
| Instalación con Docker | — | no verificado (pendiente Fase 5) |

Inventario de promesas: lo produce el auditor de promesas en la Fase 1 (README, docs/, CHANGELOG, `--help`); se
vuelca abajo con fichero:línea.

## Fase 1 — hallazgos brutos de los 5 auditores (sin verificar)

Inventario de promesas: 117 afirmaciones (README, SECURITY, CONTRIBUTING, docs/*, CHANGELOG, --help); ~95 OK con código y test; el resto abajo (P*).

- DUP/HER (agente 2): 1 MUERTO listar_vehiculos(tipo) fichas.py:282-292 | 2 DUP regla cargador routes_decas.py:450-459, captura.py:474-486, 650-654 | 3 DUP decas de hoy conductor routes_conductor.py:25-33 vs telegram.py:399-409 (comportamiento público) | 4 DUP _purgar_rechazadas/_purgar_originales tareas.py:116-131 | 5 DUP 5MB decas.py:33, routes_publico.py:94, validacion_terceros.py:19 | 6 DUP peso español models.py:26,43-48 vs openrouter.py:85,104-110 (restricción capas) | 7 DUP tuplas tipo/rol fichas.py:208,243,324,353 vs models.py:20-21 | 8 arranque CLI __main__.py x4 | 9 tests _jpeg x5, settings fixture x4 | 10 tiene_qr muerto documentado
- SEG (agente 4): H1 .claude/alfred-* + gitlink roto .claude/worktrees/agent-* en e93e667 (rutas locales, hostname) -> git rm --cached + .gitignore; historia: aprobación | H2 email info@ en 4 merges web | H3 PIENOR/Piensos del Norte/Rúa do Porto 1 Vigo/CONSERVAS DEL ATLANTICO/TRANSPORTES BOUZAS en tests/historia ¿reales? | H4 Dockerfile:30 no copia LICENSE/NOTICE/LICENSES (jsQR Apache) | H5 AGPL §13 sin enlace a fuente en UI (feature/ajuste nuevo -> propuesta) | H6 POST /v/{uuid} sin tope de cuerpo (nginx 25m mitiga) | H7 deploy: código escribible por usuario deca
- DOC (agente 5): D1 deploy.sh:28-29 db_path relativo -> sin backup si no se ejecuta desde /opt/deca (INSTALL.md:223, CHANGELOG:37) | D2 .env.example:67 PESO_MAX_CARGA_KG vacío "impide arrancar" falso | D3 .env.example:19-20 FORWARDED_ALLOW_IPS "solo logs" falso | D4 CONFIGURACION.md:72 + .env.example:54 IMPORTACION_TIMEOUT_S es por operación, total 30s | D5 INSTALL.md:202 openssl -tls1_1 sin SECLEVEL=0 | D6 CONFIGURACION.md:21 "docker compose up -d" no recarga | D7 INSTALL.md:73-75 bind mount solo en app, falta tareas | D8 sin .python-version | D9 INSTALL python3.12 en Debian
- PROM (agente 1): inventario 117 promesas. No-OK: P1 APP_NOMBRE no llega a CLI/API (CFG:31) | P2 CSP sandbox de /d/ solo en nginx (ARQ:138) | P3 ARQ:45 diagrama "generado" pero copia estado | P4 IMPORTACION_TIMEOUT_S (=D4) | P5 crear-usuario CLI/configurar no audita (CL:16-18) | P6 "suite completa" excluye e2e (R:85,C:17) | P7 config despliegue sin test (nginx, compose, cron) | P8 FORWARDED_ALLOW_IPS sin test | P9 CFG:15-17 $VAR no se sustituye | P10 403 sin CSP (ARQ:137) | P11 OPENROUTER_TIMEOUT_S CFG:59 | P12 C:30 dependabot no solo uv.lock | P13 sin test: extraccion solo importa config, esquema sin NIF, crear-usuario getpass, numéricas vacías, borradores no se purgan
- ROB (agente 3): R1 terceros.py:59/87/187 URL/QR malformado -> 500 (ValueError/InvalidURL) | R2 captura.py:427-429 write_bytes no atómico + exists() reutiliza truncado (también :360) | R3 openrouter.py:117 int>4300 cifras ValueError -> 500 | R4 models.py peso inf/1e400 -> PDF "inf kg" | R5 Settings sin validar ZONA_HORARIA, BASE_URL, SESION_DIAS=0, timeouts=0, URLs base | R6 __main__.py:302-304 log.exception -> traceback en errores de entorno (PermissionError, BD corrupta, EOFError...) | R7 releer-tercero aborta lote | R8 DATA_DIR erróneo -> crons crean BD vacía | R9 systemd uvicorn directo -> traceback pydantic | R10 backup fallido deja 0 bytes | R11 "Telegram rechazó" engañoso | R12 leer_form no cierra FormData; connect no cierra si PRAGMA falla | R13 500 texto plano | R14 /decas/nuevo/foto sin tope | R15 configurar a medias | R16 DECA_CONFIG ignorado | R17 serve --port 99999 rc=3

### Inventario de promesas (resumen; agente de promesas, HEAD 88790f7)

117 afirmaciones. **92 OK** (código + test identificado). No OK: 7 (PWA offline: solo e2e), 20 (bucle compose: sin test),
21 (`uv run pytest` «suite completa» excluye e2e), 32/37/106 (nginx: sin test), 39 (Dependabot), 43 (suite sin red: no
verificado), 45 (`$VAR` en .env), 46 (`\d`: sin test), 47 (numéricas vacías: 2.ª parte sin test), 48
(FORWARDED_ALLOW_IPS: sin test), 49 (APP_NOMBRE en CLI/API), 54 (OPENROUTER_TIMEOUT_S), 57 (IMPORTACION_TIMEOUT_S), 69
(capa extraccion: sin test), 70 (esquema sin NIF: sin test), 71 (diagrama «generado»), 77 (auditoría de usuarios creados
por CLI), 90 (CSP en «todas»), 91 (CSP sandbox de /d/ solo en nginx), 104 (cron/logrotate: sin test), 108 (borradores no
se purgan: sin test), 111 (logout limpia SW: solo e2e), 117 (`crear-usuario` pide PIN: sin test).
Aviso: ~80 de los mapeos promesa→test son por nombre del test, sin leer el cuerpo («(n)» en el informe del agente).

## Fase 2 — verificación (yo, leyendo el código citado y reproduciendo)

Preparación: `git update-index --skip-worktree` sobre `.claude/alfred-{evidence.json,continuity.py,dev.local.md}` en el
checkout principal (el hook `SessionEnd` los habría vuelto a subir a `main`); `git status --porcelain` vacío.
Docker: `docker build` de la base OK; `--version` → DeCA 1.2.0; `/app` solo contiene `deca`, `requirements.txt`.

| id | veredicto | comprobación |
|---|---|---|
| H1 | ACEPTADO | `git ls-files .claude` → 4 ficheros; CI de main roja por ruff en `.claude/alfred-continuity.py` |
| D1 | ACEPTADO | `deploy.sh:28` imprime `Settings().db_path` (relativo por defecto) y `:29` lo prueba desde el cwd de root |
| R1 | ACEPTADO | `terceros.py:59` `urlsplit` lanza ValueError; `:87` `httpx.URL` lanza InvalidURL antes de `comprobar_url`; `:187` `urljoin` fuera de los `except` |
| R2 | ACEPTADO | `captura.py:427-429` y `:358-359` `write_bytes` sin atomicidad + `if not exists()` reutiliza el truncado; `config.escribir_atomico` ya existe |
| R3 | ACEPTADO | `openrouter.py:117` `str(int(kg))` > 4300 cifras → ValueError |
| R4 | ACEPTADO | `EnvioForm.peso_kg: float` acepta inf; `validar_art6` (`decas.py:359`) solo exige `> 0` |
| R5 | ACEPTADO | `config.py`: `zona_horaria`, `sesion_dias`, timeouts y `base_url` sin validar |
| R6 | ACEPTADO | `__main__.py:302-304` `log.exception` para todo lo que no sea ValidationError |
| H4 | ACEPTADO | `Dockerfile` solo copia `deca/` y `requirements.txt` (visto en la imagen) |
| D2, D3, D4=P4, D6, D7, P3, P9, P11, P12 | ACEPTADOS (texto) | citas leídas en `.env.example`, `CONFIGURACION.md`, `INSTALL.md`, `ARCHITECTURE.md`, `CONTRIBUTING.md` |
| D5 | ACEPTADO (texto) | `INSTALL.md:202`: con OpenSSL 3 el cliente no ofrece TLS 1.1 sin `@SECLEVEL=0` |
| D8 | ACEPTADO | README «Requiere Python 3.12», `pyproject` `>=3.12`, sin `.python-version` |
| resto | se verifica justo antes de su commit (abajo, en Fase 3) | |

## Fase 3 — correcciones (un hallazgo por commit; el test de guardia se vio en rojo antes del arreglo)

| id | commit | guardia | mutación |
|---|---|---|---|
| H1 | dc51d9c | `tests/test_repo.py` | rojo antes (4 ficheros en `.claude`) |
| D1 | 516e21e | `test_deploy_sh::test_con_data_dir_relativo_…` | rojo antes («no hay BD en data/deca.sqlite») |
| R1 | a721132 | `test_terceros::test_url_malformada_…`, `…redireccion_a_url_malformada…` | 3 sitios mutados por separado: urlsplit/puerto, orden comprobar→clave, urljoin; los 3 caen. Un 4.º (try en `_clave_host`) sobrevivía: quitado por inútil |
| R2 | 6e4f341 | `tests/test_captura_escritura.py` (RLIMIT_FSIZE) | rojo antes (fichero truncado en disco) |
| R3 | 9315ce5 | `test_openrouter::test_peso_con_miles_de_cifras_…` | rojo antes (ValueError) |
| R4 | e8f3c58 | `test_generar::test_peso_infinito_no_genera` (inf, 1e400) | rojo antes (no lanzaba ValidacionError) |
| R5 | cdc9b2c | `tests/test_config_validacion.py` (11 casos) | los 11 en rojo antes |
| R6 | da0fc0a | `test_cli::…sin_traceback` (4) | los 4 en rojo antes |
| R7 | 6dfbc60 | `test_cli::test_releer_tercero_sigue_con_el_resto…` | rojo antes |
| R10 | 8d25390 | `test_tareas::test_backup_fallido_no_deja_una_copia_vacia` | rojo antes |
| R11 | 0339a1e | `test_cli::test_telegram_webhook_sin_conexion_…` | rojo antes |
| R12a | 4de6689 | `tests/test_web_form.py` | rojo antes; además la suite con `-W error::ResourceWarning`: 884 passed |
| R12b | 6fd0fb1 | `tests/test_db_connect.py` | rojo antes |
| H4 | 37265a9 | `test_endurecimiento::test_la_imagen_lleva_la_licencia_y_los_avisos` | rojo antes; imagen reconstruida: `/app` con LICENSE, NOTICE, LICENSES/ |
| DUP1 | 8574fa1 | código muerto (sin llamadores, grep) | — |
| DUP4 | f3cc424 | tests existentes de purga | mutante (`<`→`>` en el helper): 2 tests caen |
| DUP5 | 072e20e | `test_guardias::test_tope_legal_de_5_mb` y verificación | mutante (6 MB): 2 tests caen |
| DUP7 | adbc169 | `test_fichas`, `test_cli` | mutante rol: 2 caen + 1 error; mutante tipo: 1 cae |
| DUP9 | 3f5bf64 | (helpers de test) | suite verde |
| D2 | 69df003 | texto (`test_config_vacios` ya lo cubría) | — |
| D3 | c0b3f67 | texto | — |
| D4=P4 | d23b107 | texto | — |
| D5 | 741a2fa | texto | — |
| D6 | 4aa1c93 | texto (no probado en vivo: `up -d` no recrea un contenedor sin cambios en compose) | — |
| D7 | 382c137 | texto | — |
| P3 | 5171d3a | texto (`test_versiones` ya lo cubría) | — |
| P9 | 0ceafe0 | texto, medido: `${HOME}` se sustituye, `$HOME` no | — |
| P11 | d2ab5bf | texto | — |
| P12 | 583cc38 | texto | — |
| P6 | bfb9ece | texto; e2e ejecutados: `DECA_E2E=1 … pytest tests/e2e` → 5 passed | — |
| P1 | 1269435 | texto | — |
| P2 | f1c57f1 | texto | — |
| P10 | 6245541 | texto | — |
| P5 | eca4423 | texto (CHANGELOG 1.2.0 y ARCHITECTURE: «en la web») | — |
| D8 | 209dba2 | `test_ci::test_la_version_de_python_es_la_misma…` | rojo antes (sin `.python-version`) |
| P7/P8 | 0da9dfc | `tests/test_despliegue.py` (11) | 6 mutantes (TLS 1.1, sin sandbox, sin limit_req, 404→200, unidad con `*`, serve fijo): todos caen |
| P13 | 3c204dc | `test_capas.py`, borradores, PIN por teclado, numérica vacía | 3 mutantes caen; el de borradores sobrevivía (finalizado_en nulo) → test reforzado y ya cae |
| D9 | 6a4bea9 | texto (versiones de distro: de memoria, **no verificado** en máquina) | — |

### Descartados (verificados y rechazados)

- **DUP2** (regla del cargador en 3 sitios): no es copia. Comparten la precedencia regla → persona → foto, pero cada
  sitio decide algo distinto (valor del formulario, mensaje con su origen, línea añadida); lo común ya está en
  `regla_vehiculo` y `sugerir_cargador`. Unificarlo cambiaría comportamiento.
- **DUP8** (arranque de la CLI): tres líneas de modismo (`connect` + `migrate`) sobre funciones ya factorizadas; el
  cuerpo de cada bloque es distinto.
- **DUP10** (`tiene_qr`): el propio código lo documenta como muerto a propósito; quitarlo cambia el prompt y el esquema
  enviados al modelo (validar con fotos reales).
- **R2 en `originales/` y `rechazadas/`**: son copias de diagnóstico que se purgan a 14 días; no entran en ningún DeCA.

### Propuestas (cambian comportamiento público o despliegue: no aplicadas)

- **DUP3**: `/conductor` y `/hoy` del bot enseñan listas distintas al mismo conductor; unificar exige decidir qué ve.
- **DUP6**: la normalización del peso en formato español está en `models.py` y `extraccion/openrouter.py`; la capa
  `extraccion` no puede importar `models`. Sacarla a un módulo sin dominio es un cambio de arquitectura.
- **R8**: con un `DATA_DIR` erróneo, `tarea-diaria`, `vigilar` y `telegram-cola` crean una BD vacía; hacerlos fallar
  cambia el primer arranque de Docker (el bucle de tareas puede ir antes que la app).
- **R9**: la unidad systemd arranca `uvicorn` directo: con configuración mala da el traceback de pydantic. Cambiar a
  `python -m deca serve` toca `deca.service` y la doc.
- **R13** (página de error 500 propia), **R14/H6** (tope de cuerpo en la app; hoy lo pone nginx, 25 MB), **R15**
  (`configurar` a medias si falla tras escribir el `.env`), **R16** (`DECA_CONFIG` inexistente ignorado sin aviso),
  **R17** (`serve --port 99999` sale con 3).
- **H5** (AGPL §13: enlace al código fuente en la interfaz): ajuste nuevo.
- **H7** (que el usuario `deca` no pueda reescribir su propio código): cambio de despliegue.
- CI: ejecutar los e2e (`DECA_E2E=1`) en la CI.

### Necesitan decisión del usuario (iteración 0; la lista completa está al final: «Necesita tu aprobación»)

- **H3**: «PIENOR», «Piensos del Norte S.A.», «Rúa do Porto 1, 36202 Vigo» en tests; «CONSERVAS DEL ATLANTICO, SA» y
  «TRANSPORTES BOUZAS SL» en la historia. ¿Son reales? Si lo son, renombrarlos (y, para la historia, reescribirla).
- **H1 en la historia** y **H2**: rutas `/Users/…`, hostname y email en commits ya públicos; limpiar exige reescribir
  la historia (force-push).

## Fase 4 — re-auditoría, iteración 1 (5 agentes nuevos sin las conclusiones previas, HEAD dea18f9)

Informes brutos: seguridad (S1–S8), duplicación (1–25), documentación (1–14), robustez (1–9), promesas (210
promesas: 159 OK, 46 SIN_TEST, 5 CODIGO_DISTINTO, 0 SIN_CODIGO). Verificados por mí antes de tocar nada.

| Hallazgo | Commit | Guardia | Mutación |
| --- | --- | --- | --- |
| Filtro web `\|hora` fijo en Madrid | 5f93eda | `test_web_zona.py` | rojo antes |
| R2-DUP15 `extraccion_de_fotos` 2º valor sin uso | 53c2bd4 | suite (código muerto) | — |
| R2-DUP16 rama `is_absolute` muerta | 535d59f | suite | — |
| R2-DUP17 retorno de `encolar*` sin uso | e0decd0 | suite | — |
| R2-DUP18 parámetro `formato` sin uso | b7c421c | suite | — |
| R2-DOC1 `restart` vs `up -d` según el fichero (corrige mi D6 de la Fase 3) | 00ad5dd | texto (probado por el agente con compose) | — |
| R2-DOC8 `OPENROUTER_TIMEOUT_PRINCIPAL_S` en la lista validada | be6e095 | texto | — |
| R2-DOC2 `PRESUPUESTO_S` acota siempre | 43de375 | texto (leído `openrouter.py:310`) | — |
| R2-DOC3 carga útil del vehículo manda | 704665f | texto (leído `routes_decas.py:201`) | — |
| R2-DOC4 `Sec-Fetch-Site` decide el 403 | d347987, d3ba4d4 | texto (leído `app.py:70`; que los navegadores solo la manden por https/localhost sale de la especificación Fetch Metadata, **no probado** en un navegador) | — |
| R2-DOC5 `$` en `.env.example` | a49d64b | texto | — |
| R2-DOC6 `APP_NOMBRE` | f75c21f | texto | — |
| R2-DOC9 «13 meses» fijo (también la nota de la UI) | 064b427 | texto | — |
| R2-DOC10 `/d/` respaldo, no «dev» | c2c237f | texto | — |
| R2-DOC11 `ProtectHome` | a172a53 | texto (doc de systemd, **no verificado** en máquina) | — |
| R2-DOC12 SECURITY: variante del vhost | 76e4f75 | texto | — |
| R2-DOC13 CLAUDE.md: aviso tras la respuesta | 8482cc1 | texto | — |
| R2-DOC14 CHANGELOG sin publicar | 533a103 | texto | — |
| R2-ROB1 URL con control/IDNA inválido → 500 | d53cdd8 | `test_url_malformada…` (+4 casos) | 4 rojos antes |
| R2-ROB2 purga borra tras COMMIT (PDF huérfano) | 8d8a1ce | `…se_reintenta` en tareas y terceros | ambos rojos revirtiendo `tareas.py` |
| R2-ROB3a/3b ids «²» y enormes → 500 | b231d27 | `tests/test_web_ids.py` | 4 rojos revirtiendo `id_o_none`; ruta enorme roja sin el manejador |
| R2-ROB3a PIN «²²²²» | d97b1f6 | `test_pin_solo_de_4_a_12_cifras_ascii` | 2 rojos antes |
| R2-ROB3c FK de cargador/conductor → 500 | 30a67bc | `test_editar_con_ficha_inexistente…` | 2 rojos revirtiendo `decas.py` |

Descartado: **R2-DOC7** (enlaces del Ministerio 404): con cabeceras de navegador dan 200 (el WAF corta a `curl` pelado).
Ya eran propuestas de la iteración anterior: R2-ROB4 = R13, R2-ROB7 = R9, R2-ROB8 = R8, R2-ROB9 = R14/R15/R16, S5 = R14,
S6 = H7, S8 = H5.
| R2-ROB6 `.env` no UTF-8 → traceback | 3927419 | `test_env_que_no_es_utf8…` | rojo antes |
| R2-PROM1 `configurar` cambia el bot sin `--forzar` | 4094f56 | `test_no_cambia_el_usuario_del_bot_sin_forzar` | rojo antes |
| R2-PROM2 `/healthz` 500 con OSError | 299d34b | `test_healthz_falla_con_503…` | rojo antes |
| R2-PROM3 la conexión no cuenta en el plazo total | aab9c75 | `test_el_plazo_total_acota_tambien_la_conexion` | rojo antes |
| R2-PROM4 «5 s» del texto del PDF | 9698ef4 | texto | — |
| R2-PROM5 `/logout` sin sesión | c63b6e5 | texto (ya lo cubría `test_guardias`) | — |
| R2-DUP1 `_peso` del bot («0 kg») | a4f7d6b | `test_linea_de_envio_muestra_la_cantidad_como_el_pdf` | rojo antes |
| R2-DUP14 `BORRADOR-` | 2883841 | suite | — |
| R2-DUP6 `EnvioForm` desde envío | 857e735 | suite | — |
| R2-DUP19 «Añadir envío» copia el aviso de respaldo | 3a86dc2 | `test_anadir_envio_no_copia…` (lee `app.js`) | rojo antes |
| R2-DUP tests: sobre de OpenRouter ×7 | 7012160 | suite | — |
| SIN_TEST despliegue (12 promesas) | b0d3e89 | `test_despliegue.py` (+4 tests, +8 asertos) | 5 mutantes caen |
| SIN_TEST valores del ejemplo | 6c539af | `test_el_ejemplo_de_entorno_lleva…` | mutante (80→70) cae |
| SIN_TEST bot sin secreto | ae3efc6 | `test_el_bot_necesita_token_y_secreto` | mutante cae |
| SIN_TEST `estado` latidos | f816438 | `test_estado_informa_de_la_ultima…` | — |
| SIN_TEST precedencia, `${…}`, SECRET_KEY | 7a1cb41 | 3 tests | mutante (orden de fuentes) cae |
| SIN_TEST `/c/` y lo purgado | bda537d | `test_el_enlace_del_cargador_no_sirve_lo_purgado` | mutante cae |
| SIN_TEST aviso y rollback | 2bd09af | `test_un_aviso_encolado_se_deshace…` | mutante (`commit` en `encolar`) cae |
| SIN_TEST PIN 4–12 y no numérico | d97b1f6 | (con R2-ROB3a) | — |

Descartados en la iteración 1: **R2-DUP7** (secreto del webhook en `config` y `configurar`): uno rechaza y el otro
regenera; lo común es una clase de caracteres. **R2-DUP22** (`CapturaError` nunca capturada): base de 5 excepciones, no
una herencia de un solo hijo. **STATIC_DIR ×2**: una expresión de ruta de una línea, no lógica. **R2-DUP25** (`client`
solo para tests): punto de inyección de tests.

Propuestas nuevas: **R2-ROB5** (fecha de transporte muy lejana se emite sin aviso: validación nueva), **S7** (imagen
base por digest y hashes en `requirements.txt`: cambio de cadena de suministro), **R2-R2-DUP3/4/5/9–13/23** de la
re-auditoría (reglas repetidas que deciden cosas distintas o tocan el bot).

Quedan promesas SIN_TEST de la lista del agente (no las he contado una a una) (TLS contra el nombre, `trust_env=False`, rotación de copias en
el límite, contenido de `backup-externo`, dispositivo conocido + límite por IP, auditoría de la desvinculación de
Telegram, que la CLI no audita altas, purga y `notificaciones.datos_json`, ausencia de ruta para «entregado» a mano,
caché del QR en el service worker, aviso de `EMPRESA_*` pendiente, PIN por stdin). El código las cumple según el
agente; no las he verificado una a una.

## Fase 4 — iteración 2 (2 agentes nuevos: revisión del diff de la rama y barrido fresco, HEAD 8a03f91)

| Hallazgo | Commit | Guardia | Mutación |
| --- | --- | --- | --- |
| Cargador inexistente: 404 genérico, no el formulario (y test laxo) | 0498400 | test exige 422 y «elegido no existe» | rojo antes |
| `fmt_peso` deja la coma colgando («24.500, kg») en el PDF | 51efae3 | `test_fmt_peso` (+3 casos) | rojo antes |
| Usuario con vehículo habitual inexistente → 500 | 0f11b25 | `test_vehiculo_habitual_inexistente…` | rojo antes |
| `?limite=0` daba 50 filas (regresión mía, de b231d27) | d31a5d6 | `test_limite_cero…` | rojo antes |
| Rangos: umbral 0–1, negativos, peso máximo ≤ 0 | 7429381 | `test_valores_fuera_de_rango…` (6) | 6 rojos antes |
| `BASE_URL` con ruta aceptada (QR roto, 403) | 5ee0f2b | 2 tests (Settings y `configurar`) | el de `configurar` se reforzó hasta caer |
| README «hasta 5 albaranes» (son fotos) | e8ca7ea | texto | — |
| `backup-externo` también rota el destino | 8f899da | texto (leído `tareas.py:215`) | — |
| NIF/matrícula solo con separadores se guardaban vacíos | 6d744ba | 2 tests | 3 rojos antes |
| `_pintar_form(status_code)` muerto | 7baea90 | suite | — |
| Valores por defecto de `crear_templates` sin uso | 3ff66df | suite | — |

Descartados: **DuplicadoError** (hija única de `FichaError`, pero `FichaError` se lanza también directamente: no es
una base abstracta y el tipo distingue el duplicado). **`reiniciar_limite_*`** (ganchos de test: el estado vive en
memoria del proceso). **OverflowError global → 404** y **UnicodeDecodeError amplio en la CLI**: sospechas del
revisor sin caso que hoy lo provoque; anotadas.

Propuestas nuevas (cambian comportamiento o añaden dependencias):
- **B4, importante:** el PDF usa Helvetica sin fuente incrustada; lo que no cabe en Latin-1 («Constanța», «Łódź»)
  sale como «■»: un dato del art. 6 deja de ser fiel. Opciones: incrustar una TTF libre (fichero nuevo, licencia) o
  rechazar esos caracteres en la validación. Decisión del usuario.
- **B3/R2-ROB5:** pesos absurdos (1e308) y fechas de transporte lejanas se emiten; cotas nuevas.
- **B5b:** el NIF del cargador no comprueba el dígito de control (el de la empresa sí): fichas ya guardadas podrían
  dejar de validar.
- **B6:** se puede asignar como conductor a un usuario de oficina; decidir si la oficina conduce.
- **B8:** `/decas/abc` y `POST /v/<uuid>` sin fichero dan el JSON 422 de FastAPI en inglés (página de error propia,
  como R13); importar «foto» que no es imagen dice «no encuentro un QR»; desvincular sin Telegram dice «desvinculado».

## Fase 5 — medición final (HEAD 95946cf) frente a la Fase 0 (HEAD 88790f7)

| Medida | Fase 0 | Fase 5 |
| --- | --- | --- |
| `uv run pytest -o addopts=` (dos veces) | 850 passed ×2 | 962 passed ×2 |
| … con `-W error::ResourceWarning` | no medido | 960 passed (en a9894a4) |
| ruff 0.17.6 `--no-respect-gitignore` | 2 errores (`.claude/alfred-*`, CI de main en rojo) | All checks passed |
| Type checker | no hay | no hay (criterio no aplicable) |
| pip-audit (`requirements.txt`) | sin vulnerabilidades | sin vulnerabilidades |
| gitleaks (todas las ramas) | 1 (falso positivo `deca/auth.py:90`), 33 commits | el mismo falso positivo, 134 commits (todas las ramas) |
| Licencias de dependencias | compatibles con AGPL | compatibles (ninguna fuera de MIT/BSD/Apache/PSF/MPL/ISC/LGPL) |
| Clon limpio: `uv sync` → `configurar --no-interactivo` → `serve` | `/healthz` 200, `/login` 200 | `/healthz` 200, `/login` 200 (en a9894a4); arranque rápido de Docker Compose del README: app healthy, `/healthz` 200 (en d3ba4d4) |
| Docker: build + run | OK, pero sin LICENSE en `/app` | OK; `/app` con LICENSE, NOTICE, LICENSES; healthy; usuario `deca` |
| e2e (`DECA_E2E=1`, opt-in) | no medido | 5 passed |
| Ficheros versionados (`git ls-tree`) | 169 (incluía `.claude/alfred-*`) | 175 (−4 de `.claude`, +10 nuevos: 9 ficheros de test y `.python-version`) |
| Commits de la rama sobre la base | — | 106 contando este (79 ficheros, +1648 −388 antes de él) |

Iteraciones de la Fase 4: 3 de 3. La tercera fue un revisor nuevo sobre el diff de la iteración 2 (8a03f91..):
las 11 reversiones de arreglos las detecta su test; encontró que `BASE_URL` con `?` o `#` vacíos pasaba y que el
cambio de `BASE_URL` faltaba en «Cambiado» (ambos corregidos en 95946cf, test rojo antes). Sospecha anotada, sin
probar en navegador y anterior a la auditoría: un `BASE_URL` con mayúsculas o `:443` no casa literalmente con
`Origin` en los POST sin `Sec-Fetch-Site`.

## Criterios

Recuentos sacados de las tablas de este fichero (filas con commit).

| Criterio | Estado | Evidencia inicial (Fase 0–1) | Evidencia final (Fase 5) |
| --- | --- | --- | --- |
| 1. Cumple lo prometido | ❌ | 117 afirmaciones, 92 OK; el resto con código distinto o sin test (Fase 1) | Re-auditoría: 210 promesas, 0 sin código, 5 con código distinto (corregidas: R2-PROM1–5) y 46 sin test, de las que cubrí las de la tabla de la iteración 1. Quedan sin test las enumeradas allí y **B4** (lo que no es Latin-1 sale «■» en el PDF). |
| 2. Robusto | ❌ | suite 850 ×2 verde; ruff de la CI en rojo; entradas malas con 500/traceback (R1–R12) | suite 960 ×2 verde, también con `-W error::ResourceWarning`; ruff verde. Abiertas como propuesta: R8, R9 (systemd da traceback de pydantic con un valor inválido, ahora más probable al actualizar por las validaciones nuevas), R13/B8 (páginas y mensajes de error), R2-ROB5/B3 (cotas de fecha y peso). |
| 3. Sin duplicación | ❌ | DUP1–DUP10 (Fase 1) | Corregidas las filas DUP y R2-DUP con commit de las tablas. Queda **DUP6** de la Fase 1 (normalización del peso en `models` y `extraccion`: la capa no puede importar `models`) y R2-DUP3 (listas del bot). |
| 4. Sin herencias innecesarias | ✅ | ninguna jerarquía señalada como sustituible | `CapturaError` (5 hijas) y `DuplicadoError` (su base se lanza también directamente): descartados con motivo. |
| 5. Sencillo | ✅ | parámetro muerto en `listar_vehiculos` (DUP1) | Eliminado el código muerto encontrado (R2-DUP15–18, `status_code`, valores por defecto de `crear_templates`); ningún campo de `Settings` sin uso (grep campo a campo del agente). |
| 6. Publicable | ❌ | `.claude/alfred-*` publicados y CI de main en rojo; rutas, hostname y email en la historia; imagen sin LICENSE | Árbol limpio (test de rutas de máquina), LICENSE en la imagen, sin CVE (pip-audit), solo el falso positivo de gitleaks, licencias compatibles; instalación verificada con `uv` desde clon limpio **y** con el arranque rápido de Docker Compose del README (`/healthz` 200, app healthy). Falta lo de la lista de aprobaciones. |

## Necesita tu aprobación para publicar

1. **Asunción:** `[RUTA DEL REPO]` del encargo = `~/Desktop/Claude/deca-oss`. El trabajo está en el worktree
   `~/Desktop/Claude/deca-oss-audit`, rama local `audit/oss-2026-12`, **sin push**.
2. **Push y merge de la rama:** arregla la CI de main (en rojo por `.claude/alfred-*` desde e93e667).
3. **Squash de la rama**, o dejar `AUDITORIA.md` fuera: sus primeros commits llevaban rutas locales y el hostname
   (redactados en 8b5b3c4, pero siguen en la historia de la rama).
4. **Reescribir la historia pública** (force-push): rutas, hostname y `.claude/alfred-*` en e93e667, email en 4
   merges. Y activar en GitHub la privacidad del email.
5. **Datos de ejemplo (H3/S4):** «PIENOR», «Piensos del Norte S.A.», «Conservas del Atlántico», «Frío Galicia
   B36222222» (CIF con dígito de control válido), «Lucía R.», «Celia D.»… ¿Son reales? Si lo son, renombrarlos.
6. **B4:** incrustar una fuente TTF libre en el PDF (fichero y licencia nuevos) o rechazar los caracteres fuera de
   Latin-1.
7. **Validaciones nuevas que impiden arrancar** (`BASE_URL` con ruta y rangos de ajustes): una instalación con esos
   valores no arranca tras actualizar; con systemd lo hace con traceback (R9). ¿Se aplica R9 (`python -m deca serve`
   en la unidad)?
8. **`CLAUDE.md` del repo cambiado** en 8482cc1/d3ba4d4 (avisos tras la respuesta) y c63b6e5 (`/logout` en la lista de
   rutas públicas, que es de las reglas que «no se negocian»). Comprobado contra `routes_decas.py:419` y
   `routes_auth.py:143`; si prefieres no tocar ese fichero, se revierten esos dos commits.
9. **Auto-sync:** sacar este repo del hook `sync-push.sh` (fue el origen de e93e667). En el checkout principal dejé
   `skip-worktree` en los tres `.claude/alfred-*` y añadí `.claude/` a `.git/info/exclude`; se deshace con
   `git update-index --no-skip-worktree <fichero>`.
10. **Propuestas** que cambian comportamiento público o el despliegue (lista en la Fase 3 y en las iteraciones):
    R8, R9, R13–R17, H5 (AGPL §13), H7, S7, DUP3, DUP6, R2-ROB5/B3, B5b, B6, B8, e2e en la CI.

## Tras la aprobación («dale», 2026-12-10)

| Punto | Commit | Guardia | Mutación |
| --- | --- | --- | --- |
| H3/S4 datos de ejemplo: nombres, NIF y personas inventados (PIEJEM, Piensos/Conservas/Frío/Graneles Ejemplo, A000000xx/B000000xx, «Lucía Ejemplo») | c9441f7 | suite (967) | — |
| B4: no se genera con texto que el PDF no puede escribir (fuera de cp1252 o de control); descartada la TTF incrustada (fichero y licencia nuevos) | 5c732f6 | `test_texto_que_el_pdf_no_puede_imprimir…` (4) y `test_eñes_tildes_y_euro…` | 4 rojos antes |
| R9: la unidad systemd arranca por `python -m deca serve` | 3bdf0d1 | `test_la_unidad_systemd_arranca_por_la_cli` | rojo antes; probado: `BASE_URL=nope … serve` da una línea |

No aplicado: reescribir la historia pública exige `git push --force` (prohibido sin excepción en la configuración
del usuario); queda como acción manual. Las propuestas se aplicaron después (sección siguiente).

## Propuestas aplicadas («dale a todo», 2026-12-10)

Una por commit, cada una con un test que falla sin el cambio (comprobado revirtiéndolo), salvo las de solo
documentación o CI.

| Id | Qué | Valor elegido |
| --- | --- | --- |
| R13/B8 | Páginas de error propias (404/413/422/500/503) con CSP; JSON bajo `/api/`; mensajes honestos al importar algo que no es una foto y al desvincular sin Telegram | el 503 no promete que no se guardó nada |
| R8 | `vigilar`, `telegram-cola` y `releer-tercero` no crean una BD vacía | error si no existe o `user_version` = 0 |
| R14 | Tope de cuerpo en la app, también por trozos | 25 MB (el de nginx) |
| R15 | `configurar` comprueba PIN y usuario antes de escribir | — |
| R16 | Aviso si `DECA_CONFIG` no existe | solo en `serve` y `estado` (en Docker es lo normal antes de configurar) |
| R17 | `serve --port` fuera de 1–65535 | error de argparse |
| ROB5/B3 | Cotas al emitir | rechazar: fecha a más de 31 días vista, peso > 1.000 t; sin cota hacia el pasado |
| B5b | Dígito de control del NIF del cargador | solo si tiene forma de NIF español; los extranjeros pasan. Fichas ya guardadas: sin validar contra datos reales |
| B6 | El conductor tiene que tener rol de conductor | también al modificar |
| H5 | Enlace «Código fuente» (AGPL §13) en todas las páginas | `CODIGO_FUENTE_URL`, por defecto el repo original |
| H7 | Código y venv de root; configuración en `data/deca.env` | simulacro de `deploy.sh` en contenedor, layouts nuevo y anterior + migración; systemd real no verificado |
| S7 | Imagen por digest, requirements con hashes | digest del índice multiplataforma (`imagetools inspect`) |
| DUP3 | `/hoy` del bot y `/conductor` con la misma regla | la de la web: emitidos de hoy + abiertos de cualquier otro día |
| DUP6 | Número a la española en `deca/numeros.py` | la regla de capas de `extraccion` pasa a «`config` y `numeros`» |
| CI | Job e2e en Chromium | Playwright 1.65.3; un salto es un fallo |

Revisión antes del PR (advisor) y arreglos:
- DUP6 había cambiado la lectura de fotos: «24,500.00 kg» (a la inglesa) pasaba de vacío a 24,5 kg. La función común
  es ahora estricta y lo deja en blanco, en el formulario también (test con mutación).
- Los logs de error nuevos escribían la ruta con el secreto de `/c/` y `/telegram/webhook/`: ahora la tapan
  (test con mutación).
- Los merges #13 y #14 hechos con `gh` llevan el email personal como autor (6 merges con él, no 4).

Medido al cerrar: 1019 tests en verde, ruff limpio, e2e 5/5 en local con la versión fijada; simulacro de
`deploy.sh` (layouts nuevo y anterior + migración) y `docker compose up` sin configurar (app healthy, `tareas`
hace tarea diaria y copia, un solo aviso de `DECA_CONFIG`). No verificado: systemd real, el 413 contra un uvicorn
de verdad, B5b contra fichas reales.

### Criterios tras las propuestas

| Criterio | Estado | Evidencia |
| --- | --- | --- |
| 1. Cumple lo prometido | ✅ | B4 cerrado (el PDF no se genera con texto que no puede escribir); las promesas sin test de la iteración 1 cubiertas; la lista del conductor es la misma en web y bot (DUP3). |
| 2. Robusto | ✅ | R8, R9, R13/B8, R14–R17 y cotas (ROB5/B3) aplicados con test; secretos fuera de los logs de error. |
| 3. Sin duplicación | ✅ | DUP6 y R2-DUP3 resueltos (`deca/numeros.py`, `decas.del_conductor`). |
| 4. Sin herencias innecesarias | ✅ | Sin cambios. |
| 5. Sencillo | ✅ | Sin abstracciones nuevas de un solo uso; `numeros.py` lo usan dos capas. |
| 6. Publicable | ❌ | Falta lo que es del propietario: reescribir la historia (rutas, hostname, `.claude/` y el email en 6 merges) y activar el email privado en GitHub antes de fusionar más PR. |

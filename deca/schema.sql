PRAGMA foreign_keys = ON;
CREATE TABLE cargadores (
  id INTEGER PRIMARY KEY, razon_social TEXT NOT NULL, nif TEXT NOT NULL UNIQUE, domicilio TEXT NOT NULL,
  email TEXT, activo INTEGER NOT NULL DEFAULT 1, creado_en TEXT NOT NULL,
  -- v8: enlace privado del cargador a su ejemplar de cada DeCA (art. 8); NULL = sin enlace
  enlace_token TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cargadores_enlace ON cargadores(enlace_token);
CREATE TABLE vehiculos (
  id INTEGER PRIMARY KEY, matricula TEXT NOT NULL UNIQUE,
  tipo TEXT NOT NULL CHECK (tipo IN ('tractora','semirremolque','rigido')),
  autorizacion_especial TEXT, activo INTEGER NOT NULL DEFAULT 1, creado_en TEXT NOT NULL,
  -- v2: valores por defecto del vehículo (se precargan en el borrador, siempre editables)
  cargador_defecto_id INTEGER REFERENCES cargadores(id), destino_defecto TEXT,
  -- v7: semirremolque habitual (matrícula normalizada; se precarga igual que el destino)
  semirremolque_defecto TEXT,
  -- v11: carga útil máxima en kg (aviso de peso al revisar; NULL = la general, PESO_MAX_CARGA_KG)
  carga_util_max_kg REAL);
CREATE TABLE usuarios (
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, usuario TEXT NOT NULL UNIQUE, pin_hash TEXT NOT NULL,
  rol TEXT NOT NULL CHECK (rol IN ('oficina','conductor')), activo INTEGER NOT NULL DEFAULT 1,
  vehiculo_habitual_id INTEGER REFERENCES vehiculos(id), creado_en TEXT NOT NULL,
  -- v3: bot de Telegram (chat vinculado y código de un solo uso para vincularlo)
  telegram_chat_id TEXT, telegram_codigo TEXT,
  -- v6: sube al cerrar sesión o cambiar el PIN; invalida las cookies firmadas con la anterior
  sesion_version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE decas (
  id INTEGER PRIMARY KEY, numero TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  uuid_url TEXT NOT NULL UNIQUE,
  cargador_id INTEGER NOT NULL REFERENCES cargadores(id),
  transportista_razon_social TEXT NOT NULL, transportista_nif TEXT NOT NULL, transportista_domicilio TEXT,
  -- v12: cargador congelado al emitir (NULL en borradores y en los emitidos antes de v12)
  cargador_razon_social TEXT, cargador_nif TEXT, cargador_domicilio TEXT,
  fecha_transporte TEXT NOT NULL,                       -- AAAA-MM-DD
  matricula_tractora TEXT NOT NULL, matricula_semirremolque TEXT, autorizacion_especial TEXT,
  observaciones TEXT,
  estado TEXT NOT NULL CHECK (estado IN ('borrador','generado','en_ruta','entregado','sustituido','anulado')),
  conductor_id INTEGER REFERENCES usuarios(id), creado_por INTEGER NOT NULL REFERENCES usuarios(id),
  creado_en TEXT NOT NULL, modificado_en TEXT NOT NULL, generado_en TEXT, en_ruta_en TEXT, finalizado_en TEXT,
  url_activa INTEGER NOT NULL DEFAULT 0, url_desactivada_en TEXT,
  sustituye_a INTEGER REFERENCES decas(id), sustituido_por INTEGER REFERENCES decas(id), motivo_cambio TEXT,
  ruta_pdf TEXT, hash_pdf TEXT, tamano_pdf INTEGER,
  UNIQUE (numero, version));
CREATE INDEX idx_decas_fecha ON decas(fecha_transporte);
CREATE INDEX idx_decas_estado ON decas(estado);
CREATE TABLE envios (
  id INTEGER PRIMARY KEY, deca_id INTEGER NOT NULL REFERENCES decas(id) ON DELETE CASCADE,
  orden INTEGER NOT NULL, origen TEXT NOT NULL, destino TEXT NOT NULL, naturaleza TEXT NOT NULL,
  peso_kg REAL, magnitud_alternativa TEXT,            -- una de las dos obligatoria
  foto_id INTEGER REFERENCES fotos(id),
  -- v9: nº del albarán de este movimiento (un albarán = una línea; carga fraccionada = un DeCA por viaje)
  numero_albaran TEXT,
  -- v10: hora de carga (HH:MM) de este movimiento; dato interno, NO sale en el PDF
  hora_carga TEXT);
CREATE TABLE fotos (
  id INTEGER PRIMARY KEY, deca_id INTEGER REFERENCES decas(id), ruta TEXT NOT NULL, sha256 TEXT NOT NULL,
  subido_por INTEGER NOT NULL REFERENCES usuarios(id), subido_en TEXT NOT NULL,
  modelo TEXT, extraccion_json TEXT,
  -- v4: álbum de Telegram (media_group_id) al que pertenece la foto enviada al bot
  telegram_media_group TEXT);
-- v5: DeCA emitidos por terceros y cola de avisos de Telegram. Mismo texto que
-- MIGRACIONES[5] en db.py (lo comprueba un test).
CREATE TABLE IF NOT EXISTS decas_terceros (
  id INTEGER PRIMARY KEY, url_origen TEXT UNIQUE, sha256 TEXT NOT NULL,
  ruta_pdf TEXT, tamano_pdf INTEGER NOT NULL, redirecciones_json TEXT,  -- ruta_pdf NULL tras la purga
  cargador TEXT, cargador_nif TEXT, cargador_domicilio TEXT, transportista TEXT, transportista_nif TEXT,
  envios_json TEXT, autorizacion_especial TEXT, fecha_transporte TEXT,
  matricula_tractora TEXT, matricula_semirremolque TEXT, observaciones TEXT, modelo TEXT,
  validacion_estado TEXT NOT NULL CHECK (validacion_estado IN ('ok','aviso','error')),
  validacion_detalle TEXT NOT NULL,
  conductor_id INTEGER REFERENCES usuarios(id), guardado_por INTEGER NOT NULL REFERENCES usuarios(id),
  guardado_en TEXT NOT NULL, purgado_en TEXT);
CREATE INDEX IF NOT EXISTS idx_terceros_conductor ON decas_terceros(conductor_id, guardado_en);
CREATE INDEX IF NOT EXISTS idx_terceros_sha ON decas_terceros(sha256);
CREATE TABLE IF NOT EXISTS notificaciones (
  id INTEGER PRIMARY KEY, deca_id INTEGER REFERENCES decas(id), tercero_id INTEGER REFERENCES decas_terceros(id),
  chat_id TEXT NOT NULL, usuario_id INTEGER REFERENCES usuarios(id),
  tipo TEXT NOT NULL CHECK (tipo IN ('generado','modificado','anulado','importado','validacion_error','asignado')),
  datos_json TEXT,
  estado TEXT NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente','enviando','enviado','error')),
  intentos INTEGER NOT NULL DEFAULT 0, ultimo_error TEXT, proximo_intento_en TEXT NOT NULL,
  creado_en TEXT NOT NULL, enviado_en TEXT);
CREATE INDEX IF NOT EXISTS idx_notificaciones_pendientes ON notificaciones(estado, proximo_intento_en);
CREATE TABLE auditoria (
  id INTEGER PRIMARY KEY, deca_id INTEGER, accion TEXT NOT NULL, usuario_id INTEGER, usuario TEXT NOT NULL,
  fecha_hora TEXT NOT NULL, antes_json TEXT, despues_json TEXT);
CREATE TRIGGER auditoria_solo_insert_upd BEFORE UPDATE ON auditoria BEGIN SELECT RAISE(ABORT,'auditoria es append-only'); END;
CREATE TRIGGER auditoria_solo_insert_del BEFORE DELETE ON auditoria BEGIN SELECT RAISE(ABORT,'auditoria es append-only'); END;

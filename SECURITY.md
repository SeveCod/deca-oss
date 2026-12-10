# Seguridad

## Informar de una vulnerabilidad

No abras una *issue* pública. Usa el aviso privado de GitHub: en la página del repositorio, pestaña
**Security → Report a vulnerability** (GitHub Security Advisories). Incluye la versión (`python -m deca --version`), los pasos para reproducirlo y el impacto que ves. Responderemos en cuanto podamos; es un
proyecto mantenido por voluntarios, sin plazos garantizados.

Solo se da soporte a la última versión publicada.

## Limitaciones conocidas (por diseño)

- **El login por PIN se frena, no se bloquea.** Tras 5 PIN erróneos de un usuario desde una IP, o 20 de ese
  usuario desde cualquier IP, en 15 minutos, la app responde 429 sin comprobar el PIN hasta que pasa la
  ventana. El contador vive en memoria del proceso (se pierde al reiniciar). El límite de 20 no se aplica
  desde un navegador donde ese usuario ya entró (cookie firmada de dispositivo): quien conozca un nombre de
  usuario no le impide entrar desde su móvil, solo desde un dispositivo nuevo. Cuando salta, la vigilancia
  avisa a oficina por Telegram. La IP es la real solo si
  `FORWARDED_ALLOW_IPS` apunta al proxy. Añade además un límite por IP en el proxy inverso. Con nginx:

  ```nginx
  # contexto http
  limit_req_zone $binary_remote_addr zone=deca_login:10m rate=5r/m;

  # dentro del server
  location = /login {
      limit_req zone=deca_login burst=5 nodelay;
      limit_req_status 429;
      proxy_pass http://127.0.0.1:8010;
      proxy_set_header Host $host;
      proxy_set_header X-Real-IP $remote_addr;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
      proxy_set_header X-Forwarded-Proto $scheme;
  }
  ```

  El vhost de ejemplo ([`deploy/nginx-deca.conf`](deploy/nginx-deca.conf)) incluye una variante que en IPv6 cuenta
  por /64 (clave `$deca_limite`) en vez de por dirección. Usa PIN de 6 o
  más cifras para los usuarios de oficina. No publiques el puerto 8010 de la app directamente.
- **`/api/viajes` no comprueba el origen de la petición**: detrás de un proxy en la misma máquina todo llega
  desde `127.0.0.1`. Si activas `DECA_EXPORT_TOKEN`, bloquea esa ruta en el proxy público
  (`location ^~ /api/viajes { return 404; }`) y llámala desde la propia máquina.
- **Las URL públicas de los DeCA (`/d/<uuid>.pdf`) no llevan autenticación**: lo exige la norma. Su
  seguridad es el UUIDv4 aleatorio y su retirada automática tras el servicio.
- **Secretos en la ruta**: el webhook de Telegram y el enlace del cargador (`/c/<token>`) llevan el secreto
  en la URL. La app los oculta en su log de acceso; configura el proxy para no registrarlos.
- **Clave de sesión**: la app nunca firma sesiones con la `SECRET_KEY` de ejemplo: si es la de ejemplo, genera
  una aleatoria en `DATA_DIR/secret_key` (600). No puede detectar una clave débil elegida a mano.
- **DeCA de terceros (SSRF)**: la descarga de un PDF ajeno solo va a `https://` con IP pública, comprobado en
  cada redirección, y se conecta exactamente a las IP validadas (sin volver a resolver el nombre: cierra el
  *DNS rebinding*). Por eso esa descarga ignora `HTTPS_PROXY` y `SSL_CERT_FILE` del entorno. Depende de un
  atributo interno de httpx (versión fijada en `uv.lock`; un test falla si cambia).
- **Vinculación de Telegram**: el código de 6 caracteres no caduca; la app limita los `/start` con código
  erróneo (5 por chat y 50 en total por hora) para impedir la fuerza bruta.

## Buenas prácticas al desplegar

- HTTPS con TLS 1.2 o superior y HSTS (el vhost de ejemplo lo hace).
- `.env` con permisos 600 y fuera de git.
- Copias cifradas fuera de la máquina (`python -m deca backup-externo`).
- Actualizaciones de seguridad del sistema y cortafuegos con solo 80/443 abiertos al exterior.

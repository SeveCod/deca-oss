/* Service worker de DeCA.
 * - Precache del shell estático; /static/ va red primero (guardando copia) para que las versiones
 *   nuevas de app.js y app.css lleguen, y sin red se sirve la última copia.
 * - /d/ (PDF del DeCA): red primero con tope de 3,5 s; si vence y hay copia, se sirve la copia (cobertura
 *   mala ante la inspección) y la petición sigue en segundo plano. Un 410 (versión sustituida) o 404
 *   (retirada), aunque llegue tarde, borra la copia; uno a tiempo se devuelve tal cual. Sin red, la copia.
 *   Un 5xx (uvicorn caído, Cloudflare 52x) cuenta como fallo de red: sirve la copia si la hay, si no el 5xx,
 *   y nunca borra la copia.
 * - Cache-first para /qr/ y la copia y el QR original de los DeCA de terceros
 *   (/terceros/<id>/pdf y /qr.png): el conductor enseña el DeCA sin cobertura.
 * - Páginas del conductor (/conductor, /decas/<id>, /terceros/<id>): red primero y copia en PAGINAS, para
 *   abrirlas sin cobertura. app.js vacía PAGINAS y las copias de /terceros/ al cerrar sesión (móvil compartido).
 * - Nunca se guarda una respuesta redirigida (sesión caducada → login), que suplantaría a la buena.
 * - El resto, red primero sin guardar nada.
 * Los nombres CACHE y PAGINAS se repiten al principio de app.js: cambiarlos en los dos sitios.
 */
"use strict";
var CACHE = "deca-v1";
var PAGINAS = "deca-paginas";
var SHELL = [
  "/static/app.css",
  "/static/app.js",
  "/static/manifest.webmanifest",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "/static/escaner.js",
  "/static/lib/jsQR.js"
];

self.addEventListener("install", function (ev) {
  ev.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(SHELL); }).then(function () {
    return self.skipWaiting();
  }));
});

self.addEventListener("activate", function (ev) {
  ev.waitUntil(caches.keys().then(function (claves) {
    return Promise.all(claves.filter(function (k) { return k !== CACHE && k !== PAGINAS; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});

function cacheFirst(req) {
  return caches.open(CACHE).then(function (cache) {
    return cache.match(req).then(function (hit) {
      if (hit) return hit;
      return fetch(req).then(function (resp) {
        if (resp && resp.ok && !resp.redirected) cache.put(req, resp.clone());
        return resp;
      });
    });
  });
}

var TOPE_RED_PDF_MS = 3500;

function sinCopia(texto) {
  return new Response(texto, { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
}

// Devuelve {respuesta, red}: ``respuesta`` para respondWith; ``red`` para waitUntil, que mantiene vivo el SW
// hasta que llegue la respuesta tardía y se aplique su purga o su actualización de la copia.
function pdfRedPrimero(req) {
  var cacheP = caches.open(CACHE);
  var temporizador;

  // La red decide qué pasa con la copia: 410/404 la borran, un 5xx es como no tener red (copia si la hay,
  // sin borrarla), un 200 la actualiza
  var red = cacheP.then(function (cache) {
    return fetch(req).then(function (resp) {
      if (resp.status === 410 || resp.status === 404) {
        return cache.delete(req).then(function () { return resp; });
      }
      if (resp.status >= 500) {
        return cache.match(req).then(function (hit) { return hit || resp; });
      }
      if (resp.ok && !resp.redirected) return cache.put(req, resp.clone()).then(function () { return resp; });
      return resp;
    });
  });

  // A los 3,5 s sin respuesta, la copia guardada; sin copia no se resuelve y se espera a la red
  var tope = cacheP.then(function (cache) {
    return new Promise(function (resolve) {
      temporizador = setTimeout(function () {
        cache.match(req).then(function (hit) { if (hit) resolve(hit); });
      }, TOPE_RED_PDF_MS);
    });
  });
  var parar = function () { clearTimeout(temporizador); };
  red.then(parar, parar);  // si la red contesta antes, el tope ya no hace falta

  // Sin red (fetch rechazado), la copia guardada o el 503 propio
  var respuesta = Promise.race([red, tope]).catch(function () {
    return cacheP.then(function (cache) { return cache.match(req); }).then(function (hit) {
      return hit || sinCopia("Sin conexión y sin copia guardada de este DeCA.");
    });
  });
  return { respuesta: respuesta, red: red.catch(function () {}) };
}

function networkFirst(req, guardarEn) {
  return fetch(req).then(function (resp) {
    if (guardarEn && resp && resp.ok && !resp.redirected) {
      var copia = resp.clone();
      caches.open(guardarEn).then(function (c) { return c.put(req, copia); });
    }
    return resp;
  }).catch(function () {
    return caches.match(req).then(function (hit) {
      return hit || sinCopia("Sin conexión y sin copia guardada de esta página.");
    });
  });
}

self.addEventListener("fetch", function (ev) {
  var req = ev.request;
  if (req.method !== "GET") return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  var p = url.pathname;
  var tercero = /^\/terceros\/\d+\/(pdf|qr\.png)$/.test(p);
  var pagina = p === "/conductor" || /^\/(decas|terceros)\/\d+$/.test(p);
  if (p.indexOf("/d/") === 0) {
    var pdf = pdfRedPrimero(req);
    ev.respondWith(pdf.respuesta);
    ev.waitUntil(pdf.red);
  } else if (p.indexOf("/qr/") === 0 || tercero) {
    ev.respondWith(cacheFirst(req));
  } else if (p.indexOf("/static/") === 0) {
    ev.respondWith(networkFirst(req, CACHE));
  } else {
    ev.respondWith(networkFirst(req, pagina ? PAGINAS : null));
  }
});

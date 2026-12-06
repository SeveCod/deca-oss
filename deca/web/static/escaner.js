/* Escáner de DeCA de terceros: cámara trasera → QR → POST /api/terceros/importar.
 * BarcodeDetector si el navegador lo tiene; si no, jsQR sobre fotogramas de un canvas. Alternativas:
 * foto del QR (la decodifica el servidor) y pegar el enlace. Sin pantalla de confirmación intermedia.
 * El texto que llega del servidor se pinta siempre con textContent.
 */
"use strict";
(function () {
  var raiz = document.querySelector("[data-escaner]");
  if (!raiz) return;
  var video = raiz.querySelector("[data-video]");
  var lienzo = raiz.querySelector("[data-lienzo]");
  var estado = raiz.querySelector("[data-estado-escaner]");
  var resultado = document.querySelector("[data-resultado]");
  var telefono = raiz.getAttribute("data-telefono") || "";
  var flujo = null;
  var ocupado = false;

  function decir(texto) { estado.textContent = texto; }

  function parar() {
    if (flujo) { flujo.getTracks().forEach(function (t) { t.stop(); }); flujo = null; }
  }

  function nodo(etiqueta, texto, clase) {
    var el = document.createElement(etiqueta);
    if (texto) el.textContent = texto;
    if (clase) el.className = clase;
    return el;
  }

  function mostrar(datos) {
    resultado.textContent = "";
    var clase = !datos.ok || datos.estado === "error" ? "error" : (datos.estado === "aviso" ? "aviso" : "ok");
    resultado.className = "resultado " + clase;
    if (clase === "error") {
      var motivo = datos.ok ? (datos.avisos || []).join(" ") : datos.motivo;
      resultado.appendChild(nodo("p", "Hay un problema con este DeCA: " + (motivo || "error desconocido")));
      resultado.appendChild(nodo("p", "Llama a la oficina antes de salir."));
      var tel = datos.telefono || telefono;
      if (tel) {
        var llamar = nodo("a", "Llamar a la oficina", "boton grande");
        llamar.href = "tel:" + tel;
        resultado.appendChild(llamar);
      }
    } else {
      var linea = (datos.nuevo ? "Guardado" : "Ya importado") + " · " + (datos.emisor || "emisor sin leer") +
        (datos.ruta ? " · " + datos.ruta : "") + ". Lo tienes en tu lista y en Telegram.";
      resultado.appendChild(nodo("p", linea));
      if (datos.cambiado) {
        resultado.appendChild(nodo("p", "OJO: el emisor ha cambiado este DeCA desde que se guardó. " +
          "La copia guardada está desfasada: oficina ya está avisada."));
      }
      if (clase === "aviso") {
        var lista = nodo("ul");
        (datos.avisos || []).forEach(function (a) { lista.appendChild(nodo("li", a)); });
        resultado.appendChild(lista);
        resultado.appendChild(nodo("p", "La oficina ya está avisada."));
      }
    }
    if (datos.detalle) {
      var ver = nodo("a", "Ver el DeCA y su QR", "boton grande");
      ver.href = datos.detalle;
      resultado.appendChild(ver);
    }
    var otro = nodo("button", "Escanear otro", "boton grande");
    otro.type = "button";
    otro.addEventListener("click", function () { resultado.className = "resultado oculto"; ocupado = false; empezar(); });
    resultado.appendChild(otro);
  }

  function enviar(peticion) {
    decir("Descargando y comprobando el DeCA…");
    return fetch(peticion.url, { method: "POST", credentials: "same-origin", headers: peticion.cabeceras,
                                 body: peticion.cuerpo })
      .then(function (r) {
        var tipo = r.headers.get("content-type") || "";
        if (tipo.indexOf("application/json") === -1) throw new Error("sesion");
        return r.json();
      })
      .then(mostrar)
      .catch(function (e) {
        mostrar({ ok: false, motivo: e.message === "sesion" ? "la sesión ha caducado, vuelve a entrar."
                                                           : "no hay conexión con la app." });
      })
      .then(function () { decir("Apunta la cámara al QR del DeCA del consignatario."); });
  }

  function importarUrl(url) {
    if (ocupado) return;
    ocupado = true;
    parar();
    if (navigator.vibrate) navigator.vibrate(80);
    enviar({ url: "/api/terceros/importar", cabeceras: { "Content-Type": "application/json" },
             cuerpo: JSON.stringify({ url: url }) });
  }

  function buscarConDetector(detector) {
    if (!flujo) return;
    detector.detect(video).then(function (codigos) {
      var c = codigos.filter(function (x) { return /^https?:\/\//i.test(x.rawValue); })[0];
      if (c) importarUrl(c.rawValue); else setTimeout(function () { buscarConDetector(detector); }, 250);
    }).catch(function () { setTimeout(function () { buscarConDetector(detector); }, 500); });
  }

  function buscarConJsQR() {
    if (!flujo) return;
    if (video.readyState === video.HAVE_ENOUGH_DATA && window.jsQR) {
      var ancho = Math.min(video.videoWidth, 960);
      var alto = Math.round(video.videoHeight * ancho / video.videoWidth);
      lienzo.width = ancho; lienzo.height = alto;
      var ctx = lienzo.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(video, 0, 0, ancho, alto);
      var codigo = window.jsQR(ctx.getImageData(0, 0, ancho, alto).data, ancho, alto);
      if (codigo && /^https?:\/\//i.test(codigo.data)) { importarUrl(codigo.data); return; }
    }
    setTimeout(buscarConJsQR, 200);
  }

  function empezar() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      decir("Este móvil no deja usar la cámara aquí: usa «Hacer foto del QR».");
      return;
    }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false })
      .then(function (s) {
        flujo = s;
        video.srcObject = s;
        return video.play();
      })
      .then(function () {
        decir("Buscando el QR…");
        var conDetector = "BarcodeDetector" in window && window.BarcodeDetector.getSupportedFormats
          ? window.BarcodeDetector.getSupportedFormats() : Promise.resolve([]);
        return conDetector.then(function (formatos) {
          if (formatos.indexOf("qr_code") !== -1) {
            buscarConDetector(new window.BarcodeDetector({ formats: ["qr_code"] }));
          } else {
            buscarConJsQR();
          }
        });
      })
      .catch(function () { decir("No se pudo abrir la cámara: usa «Hacer foto del QR» o «Pegar enlace»."); });
  }

  raiz.querySelector("[data-empezar]").addEventListener("click", empezar);
  raiz.querySelector("[data-foto]").addEventListener("change", function (ev) {
    var f = ev.target.files && ev.target.files[0];
    if (!f || ocupado) return;
    ocupado = true;
    parar();
    var datos = new FormData();
    datos.append("foto", f);
    enviar({ url: "/api/terceros/importar-foto", cabeceras: {}, cuerpo: datos });
    ev.target.value = "";
  });
  raiz.querySelector("[data-pegar]").addEventListener("click", function () {
    raiz.querySelector("[data-form-enlace]").classList.remove("oculto");
  });
  raiz.querySelector("[data-form-enlace]").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var url = ev.target.elements.url.value.trim();
    if (url) importarUrl(url);
  });
  window.addEventListener("pagehide", parar);
})();

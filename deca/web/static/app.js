/* DeCA: JS vanilla mínimo. Sin scripts en línea (compatible con CSP script-src 'self'). */
(function () {
  "use strict";

  // Nombres de las cachés del service worker: los mismos que CACHE y PAGINAS en sw.js
  var CACHE = "deca-v1", PAGINAS = "deca-paginas";

  // Líneas de envío dinámicas: añadir / quitar, siempre al menos una
  function renumerar(contenedor) {
    contenedor.querySelectorAll("[data-envio]").forEach(function (el, i) {
      var n = el.querySelector("[data-numero]");
      if (n) n.textContent = String(i + 1);
    });
  }

  function prepararEnvios(form) {
    var contenedor = form.querySelector("[data-envios]");
    var anadir = form.querySelector("[data-anadir-envio]");
    if (!contenedor || !anadir) return;
    anadir.addEventListener("click", function () {
      var modelo = contenedor.querySelector("[data-envio]");
      if (!modelo) return;
      var copia = modelo.cloneNode(true);
      copia.querySelectorAll("input").forEach(function (inp) {
        inp.value = "";
        inp.removeAttribute("data-confianza");
        inp.removeAttribute("data-regla-valor");
        inp.removeAttribute("data-aviso");
      });
      // Ni las notas ni las sugerencias de la lectura (tampoco la del modelo de respaldo), ni la nota de la regla
      // (vive solo bajo la primera línea)
      copia.querySelectorAll("[data-aviso-nota], [data-sugerencia], [data-nota-regla], [data-aviso-respaldo]").forEach(function (n) { n.remove(); });
      contenedor.appendChild(copia);
      renumerar(contenedor);
      var primero = copia.querySelector("input:not([type=hidden])");
      if (primero) primero.focus();
    });
    contenedor.addEventListener("click", function (ev) {
      var boton = ev.target.closest("[data-quitar-envio]");
      if (!boton) return;
      var filas = contenedor.querySelectorAll("[data-envio]");
      var fila = boton.closest("[data-envio]");
      if (filas.length <= 1) {
        fila.querySelectorAll("input").forEach(function (inp) { inp.value = ""; });
        return;
      }
      // La nota de la regla de destino vive bajo la primera línea: si se quita esa, pasa a la nueva primera
      var nota = fila.querySelector('[data-nota-regla="destino"]');
      fila.remove();
      var destino = contenedor.querySelector('input[name="envio_destino"]');
      if (nota && destino) {
        destino.closest("label").after(nota);
        nota.classList.toggle("oculto", destino.getAttribute("data-confianza") !== "regla");
      }
      renumerar(contenedor);
    });
  }

  // Regla del vehículo: al cambiar la tractora, si su <option> del datalist trae
  // data-cargador-defecto / data-destino-defecto / data-semirremolque-defecto, fija el cargador, el
  // destino de cada línea de envío y el semirremolque.
  // Solo pisa un campo vacío o uno que aún tiene el valor que puso la regla (data-regla-valor);
  // una elección manual nunca se sobrescribe. Si la tractora nueva no tiene regla para ese campo,
  // el valor puesto por la regla anterior se vacía para que la persona lo elija.
  function normalizarMatricula(valor) {
    return (valor || "").toUpperCase().replace(/[\s.\-]+/g, "");
  }

  function marcarRegla(campo, nota, valor) {
    if (valor) {
      campo.setAttribute("data-regla-valor", valor);
      campo.setAttribute("data-confianza", "regla");
    } else {
      campo.removeAttribute("data-regla-valor");
      if (campo.getAttribute("data-confianza") === "regla") campo.removeAttribute("data-confianza");
    }
    if (nota) nota.classList.toggle("oculto", !valor);
  }

  function aplicarReglaCampo(campo, nota, valorRegla, esOpcionValida) {
    if (!campo) return;
    var previo = campo.getAttribute("data-regla-valor") || "";
    var actual = campo.value.trim();
    var libre = actual === "" || (previo !== "" && actual === previo);
    if (!libre) return;
    if (valorRegla && esOpcionValida(valorRegla)) {
      campo.value = valorRegla;
      marcarRegla(campo, nota, valorRegla);
    } else if (previo !== "") {
      campo.value = "";
      marcarRegla(campo, nota, "");
    }
  }

  function prepararReglaVehiculo(form) {
    var tractora = form.querySelector("[data-regla-origen]");
    var lista = tractora && tractora.list;
    var cargador = form.querySelector("[data-regla-cargador]");
    var notaCargador = form.querySelector('[data-nota-regla="cargador"]');
    var semi = form.querySelector("[data-regla-semi]");
    var notaSemi = form.querySelector('[data-nota-regla="semirremolque"]');
    if (!tractora || !lista) return;

    function destinos() { return form.querySelectorAll('input[name="envio_destino"]'); }
    // La nota de la regla solo existe bajo la primera línea
    var notaDestino = form.querySelector('[data-nota-regla="destino"]');

    function aplicar(ev) {
      var clave = normalizarMatricula(tractora.value);
      var opcion = null;
      Array.prototype.forEach.call(lista.options, function (o) {
        if (normalizarMatricula(o.value) === clave) opcion = o;
      });
      // Mientras se teclea solo se aplica al coincidir con un vehículo; vaciar espera al «change»
      if (!opcion && ev && ev.type === "input") return;
      var cargadorRegla = opcion ? (opcion.getAttribute("data-cargador-defecto") || "") : "";
      var destinoRegla = opcion ? (opcion.getAttribute("data-destino-defecto") || "") : "";
      var semiRegla = opcion ? (opcion.getAttribute("data-semirremolque-defecto") || "") : "";
      aplicarReglaCampo(cargador, notaCargador, cargadorRegla, function (v) {
        return !!cargador.querySelector('option[value="' + v + '"]');
      });
      destinos().forEach(function (campo, i) {
        aplicarReglaCampo(campo, i === 0 ? notaDestino : null, destinoRegla, function () { return true; });
      });
      aplicarReglaCampo(semi, notaSemi, semiRegla, function () { return true; });
    }

    tractora.addEventListener("change", aplicar);
    tractora.addEventListener("input", aplicar);

    // Si la persona cambia a mano un campo fijado por la regla, deja de marcarse como tal
    function soltar(campo, nota) {
      if (!campo) return;
      var previo = campo.getAttribute("data-regla-valor") || "";
      if (previo !== "" && campo.value.trim() !== previo) {
        if (campo.getAttribute("data-confianza") === "regla") campo.removeAttribute("data-confianza");
        if (nota) nota.classList.add("oculto");
      }
    }
    if (cargador) cargador.addEventListener("change", function () { soltar(cargador, notaCargador); });
    form.addEventListener("input", function (ev) {
      var i = Array.prototype.indexOf.call(destinos(), ev.target);
      if (i >= 0) soltar(ev.target, i === 0 ? notaDestino : null);
      if (ev.target === semi) soltar(semi, notaSemi);
    });
  }

  // La primera corrección a mano del campo (al escribir o al elegir) ejecuta ``fn`` una sola vez
  function alCorregir(el, fn) {
    el.addEventListener("input", fn, { once: true });
    el.addEventListener("change", fn, { once: true });
  }

  function quitarAviso(el) {
    el.removeAttribute("data-aviso");
    var nota = el.parentNode && el.parentNode.querySelector("[data-aviso-nota]");
    if (nota) nota.remove();
  }

  // Pone (o quita, si aviso es vacío) el aviso de peso de una línea con la nota que dio el servidor
  function marcarPeso(linea, aviso) {
    var campo = linea.querySelector('[name="envio_peso_kg"]');
    if (!campo) return;
    if (!aviso) { quitarAviso(campo); return; }
    var nota = campo.parentNode.querySelector("[data-aviso-nota]");
    if (!nota) {
      nota = document.createElement("span");
      nota.className = "aviso-campo";
      nota.setAttribute("data-aviso-nota", "");
      campo.insertAdjacentElement("afterend", nota);
    }
    nota.textContent = aviso;
    if (!campo.hasAttribute("data-aviso")) {
      campo.setAttribute("data-aviso", "");
      alCorregir(campo, function () { quitarAviso(campo); });
    }
  }

  // La carga útil depende de la tractora: al cambiarla, o al cambiar un peso o una magnitud, el servidor
  // recalcula los avisos de peso de cada línea y el de la suma (coherencia.aviso_peso/aviso_suma). Aquí no se
  // calcula nada: la regla es una sola. Solo marcan, nunca cambian un valor
  function prepararAvisosPeso(form) {
    var tractora = form.querySelector("[data-regla-origen]");
    var suma = form.querySelector("[data-suma-carga]");
    if (!tractora || !suma) return;
    var espera = null;
    function pedir() {
      var lineas = form.querySelectorAll("[data-envio]");
      var q = new URLSearchParams();
      q.append("tractora", tractora.value);
      lineas.forEach(function (l) {
        q.append("peso", l.querySelector('[name="envio_peso_kg"]').value);
        q.append("magnitud", l.querySelector('[name="envio_magnitud_alternativa"]').value);
      });
      fetch("/decas/avisos-peso?" + q.toString(), { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          lineas.forEach(function (l, i) { marcarPeso(l, d.lineas[i]); });
          suma.textContent = d.suma || "";
          suma.classList.toggle("oculto", !d.suma);
        })
        .catch(function () {});
    }
    function programar() { clearTimeout(espera); espera = setTimeout(pedir, 300); }
    tractora.addEventListener("input", programar);
    tractora.addEventListener("change", programar);
    form.addEventListener("change", function (ev) {
      var n = ev.target.name;
      if (n === "envio_peso_kg" || n === "envio_magnitud_alternativa") programar();
    });
  }

  // Un campo corregido a mano deja de pintarse con la confianza de la lectura y pierde el aviso de coherencia
  function prepararConfianza(form) {
    form.querySelectorAll("[data-confianza]").forEach(function (el) {
      alCorregir(el, function () { el.removeAttribute("data-confianza"); });
    });
    form.querySelectorAll("[data-aviso]").forEach(function (el) {
      alCorregir(el, function () { quitarAviso(el); });
    });
    // Sugerencia de un toque: rellena el campo con el valor ya usado solo al pulsarla (nunca sola)
    form.addEventListener("click", function (ev) {
      var boton = ev.target.closest("[data-sugerencia]");
      if (!boton) return;
      ev.preventDefault();
      var etiqueta = boton.closest("label");
      var campo = etiqueta && etiqueta.querySelector("input");
      if (!campo) return;
      campo.value = boton.getAttribute("data-sugerencia");
      campo.dispatchEvent(new Event("input", { bubbles: true }));
      boton.remove();
    });
  }

  // Subida de fotos: nombres elegidos, máximo data-max (un albarán por foto) y aviso de espera
  function prepararFotos(form) {
    var input = form.querySelector("input[type=file]");
    var nombres = form.querySelector("[data-nombres]");
    var max = input && parseInt(input.getAttribute("data-max"), 10);
    if (input && nombres) {
      input.addEventListener("change", function () {
        var n = input.files ? input.files.length : 0;
        nombres.textContent = n > max ? "Máximo " + max + " albaranes: elige menos."
          : (n ? n + " albarán(es) elegido(s)" : "");
      });
    }
    form.addEventListener("submit", function (ev) {
      if (input && input.files && input.files.length > max) { ev.preventDefault(); return; }
      var espera = form.querySelector("[data-mensaje-espera]");
      var botones = form.querySelectorAll("button[type=submit]");
      if (!window.FormData) {  // navegador sin FormData: envío normal, sin vigilancia
        if (espera) espera.classList.remove("oculto");
        botones.forEach(function (b) { b.disabled = true; });
        return;
      }
      ev.preventDefault();
      subirFotos(form, espera, botones);
    });
  }

  // Subida por XHR con progreso y vigilancia: con mala cobertura (puerto, túnel) el cuerpo se queda parado y
  // nginx corta con 408 a los 60 s; un envío normal dejaba «Leyendo…» para siempre. Aquí, si no avanza ni un
  // byte en PARADA_SUBIDA_MS o la lectura pasa de TOPE_LECTURA_MS, se avisa y se puede repetir (las fotos
  // siguen elegidas). Todas las respuestas de la ruta son redirecciones: el XHR las sigue y se navega a la final.
  var PARADA_SUBIDA_MS = 25000, TOPE_LECTURA_MS = 120000;

  function subirFotos(form, espera, botones) {
    var xhr = new XMLHttpRequest();
    var leyendo = false, marca = Date.now(), porcentaje = -1;  // marca: último avance (subida) o inicio de la lectura
    function mostrar(texto, error) {
      if (!espera) return;
      espera.textContent = texto;
      espera.classList.remove("oculto");
      espera.classList.toggle("aviso", !!error);
    }
    function fallar(texto) {
      clearInterval(vigilante);
      xhr.abort();
      botones.forEach(function (b) { b.disabled = false; });
      mostrar(texto, true);
    }
    var vigilante = setInterval(function () {
      if (Date.now() - marca <= (leyendo ? TOPE_LECTURA_MS : PARADA_SUBIDA_MS)) return;
      fallar(leyendo
        ? "La lectura tarda demasiado. Mira en la lista por si el borrador ya se creó antes de repetir."
        : "La subida se ha parado (poca cobertura). Vuelve a intentarlo cuando tengas mejor señal.");
    }, 3000);
    xhr.upload.onprogress = function (e) {
      marca = Date.now();
      var pct = e.lengthComputable ? Math.round(100 * e.loaded / e.total) : -1;
      if (pct !== porcentaje) { porcentaje = pct; if (pct >= 0) mostrar("Subiendo fotos… " + pct + " %", false); }
    };
    xhr.upload.onload = function () {
      leyendo = true;
      marca = Date.now();
      mostrar("Leyendo los albaranes… puede tardar hasta un minuto.", false);
    };
    xhr.onerror = function () { fallar("No se pudo enviar la foto (sin conexión). Vuelve a intentarlo."); };
    xhr.onload = function () {
      if (xhr.status >= 200 && xhr.status < 300) {
        clearInterval(vigilante);
        window.location.href = xhr.responseURL || "/decas/nuevo";
      } else {
        fallar("El servidor no pudo leer la foto (código " + xhr.status + "). Vuelve a intentarlo.");
      }
    };
    botones.forEach(function (b) { b.disabled = true; });
    mostrar("Subiendo fotos…", false);
    xhr.open("POST", form.getAttribute("action"));
    xhr.send(new FormData(form));
  }

  // Sin cobertura: el service worker guarda las páginas del conductor; aquí se adelantan las de cada
  // tarjeta (detalle, PDF y QR) para poder abrirlas en el puerto sin haberlas visitado antes.
  function guardarPagina(cache, url) {
    return fetch(url, { credentials: "same-origin" }).then(function (resp) {
      if (resp.ok && !resp.redirected) return cache.put(url, resp);
    });
  }

  // Versiones sustituidas del DeCA abierto: fuera de la caché, para no enseñar sin cobertura un PDF que ya no vale
  function purgarRetiradas() {
    var el = document.querySelector("[data-retiradas]");
    if (!el) return;
    var urls = el.getAttribute("data-retiradas").split(" ").filter(Boolean);
    [CACHE, PAGINAS].forEach(function (nombre) {
      caches.open(nombre).then(function (c) {
        return Promise.all(urls.map(function (u) { return c.delete(u); }));
      }).catch(function () {});
    });
  }

  function prepararOffline() {
    if (!("serviceWorker" in navigator) || !("caches" in window)) return;
    purgarRetiradas();
    var conPdf = document.querySelectorAll("[data-pdf-url]");
    var tarjetas = document.querySelectorAll("a.tarjeta-deca[data-offline]");
    if (!conPdf.length && !tarjetas.length) return;
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {});
    var ficheros = [];
    conPdf.forEach(function (el) { ficheros.push(el.getAttribute("data-pdf-url"), el.getAttribute("data-qr-url")); });
    // En serie y sin repetir lo ya guardado (la URL lleva el uuid: no cambia): todo de golpe saturaba la línea
    // del móvil y el limit_req de nginx justo antes de subir la foto del albarán
    var hecho = caches.open(CACHE).then(function (c) {
      return enSerie(ficheros, function (u) {
        return c.match(u).then(function (hit) { return hit || c.add(u); });
      });
    }).catch(function () {});
    if (!tarjetas.length) return;
    hecho.then(function () { return caches.open(PAGINAS); }).then(function (c) {
      var paginas = [location.pathname];
      tarjetas.forEach(function (a) { paginas.push(a.getAttribute("href")); });
      return enSerie(paginas, function (u) { return guardarPagina(c, u); });
    }).catch(function () {});
  }

  // Una a una; un fallo (sin red, 5xx) no corta el resto
  function enSerie(items, fn) {
    return items.reduce(function (previa, x) {
      return previa.then(function () { return fn(x); }).catch(function () {});
    }, Promise.resolve());
  }

  // Antes de generar: avisos de datos poco razonables (no bloquean; la persona confirma o corrige)
  var DIAS_ATRAS = 1, DIAS_ADELANTE = 7;

  function avisosRazonables(form) {
    var avisos = [];
    var fecha = form.querySelector("[name=fecha_transporte]");
    var hoy = form.getAttribute("data-hoy");
    if (fecha && fecha.value && hoy) {
      var dias = Math.round((Date.parse(fecha.value) - Date.parse(hoy)) / 86400000);
      if (dias < -DIAS_ATRAS) avisos.push("La fecha del transporte es de hace " + (-dias) + " días.");
      if (dias > DIAS_ADELANTE) avisos.push("La fecha del transporte es dentro de " + dias + " días.");
      var conf = fecha.getAttribute("data-confianza");
      if (conf === "baja" || conf === "media") avisos.push("La fecha se leyó de la foto con poca seguridad: compruébala.");
    }
    var suma = form.querySelector("[data-suma-carga]");
    if (suma && suma.textContent.trim()) avisos.push(suma.textContent.trim());
    // Campos de las líneas: los avisos que marcó el servidor (coherencia.revisar_envio) y nadie ha corregido
    // todavía; aquí no se recalcula nada, la regla es una sola
    form.querySelectorAll("[data-envio]").forEach(function (linea, i) {
      linea.querySelectorAll("[data-aviso]").forEach(function (campo) {
        var etiqueta = campo.closest("label");
        var nombre = etiqueta ? etiqueta.firstChild.textContent.trim() : campo.name;
        var nota = etiqueta && etiqueta.querySelector("[data-aviso-nota]");
        avisos.push("Envío " + (i + 1) + " · " + nombre + ": " + (nota ? nota.textContent.trim() : "revísalo") +
                    (campo.value ? " (" + campo.value + ")" : ""));
      });
    });
    return avisos;
  }

  function prepararAvisos(form) {
    var modificar = /\/modificar$/.test(form.getAttribute("action") || "");
    form.addEventListener("submit", function (ev) {
      var boton = ev.submitter;
      var generar = modificar || (boton && /\/generar$/.test(boton.getAttribute("formaction") || ""));
      if (!generar) return;
      var avisos = avisosRazonables(form);
      if (avisos.length && !window.confirm("Revisa antes de generar:\n\n- " + avisos.join("\n- ") +
                                            "\n\n¿Generar igualmente?")) {
        ev.preventDefault();
        ev.stopImmediatePropagation();  // que no se active el «Generando…»
      }
    });
  }

  // Acciones definitivas (p. ej. renovar o revocar un enlace): pedir confirmación
  function prepararConfirmaciones() {
    document.querySelectorAll("form[data-confirmar]").forEach(function (form) {
      form.addEventListener("submit", function (ev) {
        if (!window.confirm(form.getAttribute("data-confirmar"))) ev.preventDefault();
      });
    });
  }

  // Cerrar sesión borra las páginas guardadas y las copias de los DeCA de terceros (/terceros/<id>/pdf y
  // /qr.png, que sw.js sirve cache-first): el siguiente que use el móvil no ve las del anterior. El shell
  // estático y los /d/ y /qr/ (públicos) se quedan en CACHE.
  function borrarTerceros() {
    return caches.open(CACHE).then(function (c) {
      return c.keys().then(function (peticiones) {
        return Promise.all(peticiones.filter(function (r) {
          return new URL(r.url).pathname.indexOf("/terceros/") === 0;
        }).map(function (r) { return c.delete(r); }));
      });
    });
  }

  function prepararLogout() {
    var form = document.querySelector('form[action="/logout"]');
    if (!form || !("caches" in window)) return;
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      Promise.all([caches.delete(PAGINAS), borrarTerceros()]).catch(function () {}).then(function () {
        form.submit();
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".formulario-deca").forEach(function (form) {
      prepararEnvios(form);
      prepararConfianza(form);
      prepararReglaVehiculo(form);
      prepararAvisosPeso(form);
      prepararAvisos(form);
    });
    document.querySelectorAll("form[data-espera]").forEach(prepararFotos);
    prepararOffline();
    prepararLogout();
    prepararConfirmaciones();
  });
})();

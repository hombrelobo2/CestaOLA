/* SPDX-License-Identifier: GPL-3.0-or-later · CestaOLA · Code por Hombrelobo */
// CestaOLA — pequeños detalles de interfaz (sin dependencias)
(function () {
  function euros(cent) {
    return (cent / 100).toLocaleString('es-ES', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' €';
  }

  // Contador de papeletas con importe en vivo
  document.querySelectorAll('[data-contador]').forEach(function (caja) {
    var input = caja.querySelector('input');
    var precio = parseInt(caja.dataset.precio, 10) || 0;
    var max = parseInt(input.max, 10) || 50;
    var salida = document.querySelector(caja.dataset.importe);
    function pintar() {
      var v = Math.max(1, Math.min(max, parseInt(input.value, 10) || 1));
      if (salida) salida.textContent = euros(v * precio);
    }
    caja.querySelectorAll('button').forEach(function (b) {
      b.addEventListener('click', function () {
        var v = (parseInt(input.value, 10) || 1) + parseInt(b.dataset.paso, 10);
        input.value = Math.max(1, Math.min(max, v));
        pintar();
      });
    });
    input.addEventListener('input', pintar);
    pintar();
  });

  // Copiar al portapapeles
  document.querySelectorAll('[data-copiar]').forEach(function (b) {
    b.addEventListener('click', function () {
      var texto = b.dataset.copiar, original = b.textContent;
      function ok() { b.textContent = '¡Copiado!'; setTimeout(function () { b.textContent = original; }, 1600); }
      if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(texto).then(ok, function () { window.prompt('Copia:', texto); });
      else window.prompt('Copia:', texto);
    });
  });

  // Compartir (menú nativo del móvil o WhatsApp)
  document.querySelectorAll('[data-compartir]').forEach(function (b) {
    b.addEventListener('click', function () {
      var url = b.dataset.compartir, texto = b.dataset.texto || '';
      if (navigator.share) { navigator.share({ title: document.title, text: texto, url: url }).catch(function () {}); }
      else window.open('https://wa.me/?text=' + encodeURIComponent(texto + ' ' + url), '_blank');
    });
  });

  // Compartir un PDF (resguardo) como archivo: WhatsApp, Telegram, correo... desde el móvil.
  // Si el navegador no permite compartir archivos, se abre el PDF y se copia el texto.
  document.querySelectorAll('[data-compartir-pdf]').forEach(function (b) {
    b.addEventListener('click', function () {
      var url = b.dataset.compartirPdf, nombre = b.dataset.nombre || 'resguardo.pdf', texto = b.dataset.texto || '';
      var original = b.textContent; b.textContent = '…';
      fetch(url + (url.indexOf('?') < 0 ? '?' : '&') + 't=' + Date.now(), { credentials: 'same-origin' })
        .then(function (r) {
          if (!r.ok) throw new Error(r.status);
          // El nombre del archivo lo decide el servidor (Content-Disposition), igual al descargar que al compartir
          var cd = r.headers.get('Content-Disposition') || '', m = cd.match(/filename\*=UTF-8''([^;]+)/i) || cd.match(/filename="?([^";]+)"?/i);
          if (m) { try { nombre = decodeURIComponent(m[1]); } catch (e) { nombre = m[1]; } }
          return r.blob();
        })
        .then(function (blob) {
          var f = new File([blob], nombre, { type: 'application/pdf' });
          if (navigator.canShare && navigator.canShare({ files: [f] })) {
            return navigator.share({ files: [f], text: texto, title: nombre });
          }
          window.open(URL.createObjectURL(blob), '_blank');
          if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(texto);
        })
        .catch(function (e) { if (e && e.name !== 'AbortError') window.open(url, '_blank'); })
        .then(function () { b.textContent = original; });
    });
  });

  // Descripciones de los lotes: plegadas a 2 líneas, se despliegan bajo demanda
  document.querySelectorAll('.ver-mas').forEach(function (b) {
    var p = document.getElementById(b.getAttribute('aria-controls'));
    if (!p) return;
    if (p.scrollHeight > p.clientHeight + 2) b.hidden = false;   // solo si de verdad hay más texto
    else p.classList.remove('plegada');
    b.addEventListener('click', function () {
      var abrir = p.classList.contains('plegada');
      p.classList.toggle('plegada', !abrir);
      b.setAttribute('aria-expanded', abrir ? 'true' : 'false');
      b.textContent = abrir ? 'Ver menos ▴' : 'Ver qué incluye ▾';
      if (!abrir) b.closest('.lote').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    });
  });

  // Nombre del archivo de copia elegido
  var copia = document.getElementById('copia');
  if (copia) copia.addEventListener('change', function () {
    var n = document.getElementById('copia-nombre');
    if (n && copia.files[0]) n.textContent = '✓ ' + copia.files[0].name;
  });

  // Nombres de los tickets elegidos
  var tk = document.getElementById('tickets-archivo');
  if (tk) tk.addEventListener('change', function () {
    var n = document.getElementById('tickets-nombres');
    if (n) n.textContent = tk.files.length ? '✓ ' + Array.prototype.map.call(tk.files, function (f) { return f.name; }).join(', ') : '';
  });

  // Tickets: mostrar u ocultar los lotes que ya tienen ticket
  var todos = document.getElementById('tk-todos');
  if (todos) todos.addEventListener('change', function () {
    var caja = document.getElementById('tk-lotes');
    caja.querySelectorAll('label.ya-tiene').forEach(function (l) { l.hidden = !todos.checked; });
    var visibles = caja.querySelectorAll('label:not([hidden])').length;
    var v = caja.querySelector('.vacio'); if (v) v.hidden = visibles > 0;
  });

  // Cuenta atrás (parte de los segundos que calcula el servidor: no depende del reloj del móvil)
  document.querySelectorAll('.cuenta-atras[data-restante]').forEach(function (c) {
    var fin = Date.now() + parseInt(c.dataset.restante, 10) * 1000;
    function dos(n) { return (n < 10 ? '0' : '') + n; }
    function pintar() {
      var r = Math.max(0, Math.round((fin - Date.now()) / 1000));
      if (r <= 0) {
        c.innerHTML = '<div class="cuenta-titulo fin"></div>';
        c.firstChild.textContent = c.dataset.fin;
        clearInterval(t);
        return;
      }
      var u = { d: Math.floor(r / 86400), h: dos(Math.floor(r % 86400 / 3600)), m: dos(Math.floor(r % 3600 / 60)), s: dos(r % 60) };
      Object.keys(u).forEach(function (k) { var b = c.querySelector('[data-u="' + k + '"]'); if (b) b.textContent = u[k]; });
    }
    var t = setInterval(pintar, 1000);
    if (parseInt(c.dataset.restante, 10) > 0) pintar();
  });

  // Empezar de cero: el botón solo se activa al escribir la frase exacta
  var conf = document.getElementById('confirmacion'), btnR = document.getElementById('btn-reinicio');
  if (conf && btnR) {
    var norm = function (t) { return t.trim().replace(/\s+/g, ' ').toUpperCase(); };
    var revisar = function () { btnR.disabled = norm(conf.value) !== norm(conf.dataset.frase); };
    conf.addEventListener('input', revisar); revisar();
  }

  // Sorteo: «Entregado / Pendiente» aparece al elegir ganador; «dónde» solo si está pendiente
  // Sorteo: cada lote se guarda solo en cuanto cambias su premiado o su entrega
  document.querySelectorAll('li[data-autoguardar]').forEach(function (li) {
    var form = li.closest('form'), aviso = li.querySelector('.estado-guardado');
    var csrf = form && form.querySelector('input[name="_csrf"]');
    var turno = 0;
    li.querySelectorAll('select, input[type=text]').forEach(function (sel) {
      sel.addEventListener('change', function () { setTimeout(guardar, 0); });   // tras los demás cambios del lote
      function guardar() {
        var datos = new FormData();
        datos.append('_csrf', csrf ? csrf.value : '');
        li.querySelectorAll('select, input[type=text]').forEach(function (s) { datos.append(s.name, s.value); });
        var mio = ++turno;
        aviso.className = 'estado-guardado'; aviso.textContent = 'Guardando…';
        var g = li.querySelector('select[name^="ganador_"]');
        if (g) g.classList.toggle('asignado', !!g.value);
        fetch(li.dataset.autoguardar, { method: 'POST', body: datos, credentials: 'same-origin' })
          .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
          .then(function () { if (mio === turno) { aviso.className = 'estado-guardado ok'; aviso.textContent = '✓ Guardado'; } })
          .catch(function () {
            if (mio === turno) { aviso.className = 'estado-guardado error'; aviso.textContent = '⚠ No se ha guardado: pulsa «Guardar premiados»'; }
          });
      }
    });
  });

  document.querySelectorAll('.entrega[data-ganador]').forEach(function (e) {
    var g = document.querySelector('select[name="' + e.dataset.ganador + '"]');
    var est = e.querySelector('.sel-entrega'), donde = e.querySelector('.sel-guardado');
    var quien = e.querySelector('.txt-recogido');
    function pintar() {
      e.hidden = !g.value;
      if (donde) donde.hidden = est.value !== 'pendiente';
      if (quien) quien.hidden = est.value !== 'otro';
    }
    if (g) g.addEventListener('change', function () {
      if (g.value && est && g.dataset.antes === '') est.value = 'entregado';   // recién asignado: entregado por defecto
      g.dataset.antes = g.value;
      pintar();
    });
    if (g) g.dataset.antes = g.value;
    if (est) est.addEventListener('change', function () { pintar(); if (est.value === 'otro' && quien) quien.focus(); });
  });
  // Confirmación para acciones peligrosas
  document.querySelectorAll('[data-confirmar]').forEach(function (f) {
    f.addEventListener('submit', function (e) { if (!window.confirm(f.dataset.confirmar)) e.preventDefault(); });
  });

  // Vista previa de la foto antes de subirla
  document.querySelectorAll('input[type=file][data-previa]').forEach(function (inp) {
    inp.addEventListener('change', function () {
      var img = document.querySelector(inp.dataset.previa);
      if (img && inp.files && inp.files[0]) { img.src = URL.createObjectURL(inp.files[0]); img.hidden = false; }
      var n = document.getElementById('foto-nombre');
      if (n && inp.files && inp.files[0]) n.textContent = '✓ ' + inp.files[0].name + ' (se guardará al pulsar Guardar lote)';
    });
  });
})();

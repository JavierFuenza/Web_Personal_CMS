// App para publicar desde el movil (PWA). Sin framework: rutas por hash,
// vistas construidas con el helper `h` (nunca innerHTML con datos).
//
// Habla con el mismo Worker del panel, detras de Cloudflare Access:
//   /app/api/*            endpoints de la app (src/app_api.py)
//   /app/api/guestbook    moderacion del libro de visitas (src/guestbook_admin.py)
//   /app/api/newsletter   estadisticas y avisos (src/newsletter.py)
//   /app/api/pagina       textos fijos del sitio (perfil, fijado, /ahora, ...)
//   /upload-url           URL firmada para subir directo a R2 (la usa el panel)

const SITE = 'https://javierfuenzam.com';
const MAX_NOTE = 500;
const DRAFT_KEY = 'app:escrito-sin-guardar';

const $view = document.getElementById('view');
const $topL = document.getElementById('top-l');
const $topR = document.getElementById('top-r');
const $title = document.getElementById('top-title');
const $aviso = document.getElementById('aviso');
const $badge = document.getElementById('badge-visitas');

let me = null;        // {email, media_base}
let leaving = null;   // funcion que avisa si hay cambios sin guardar
let flash = null;     // aviso que debe sobrevivir al siguiente cambio de vista

// --- utilidades ---------------------------------------------------------------

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'value') el.value = v;
    // style por CSSOM: setAttribute('style') lo bloquea la CSP (style-src 'self', CMS-06).
    else if (k === 'style') el.style.cssText = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

class SessionExpired extends Error {}

async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, redirect: 'manual', credentials: 'same-origin', headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new Error('Sin conexión. Revisa la red e intenta de nuevo.');
  }
  // Access redirige al login cuando la sesion vence: con redirect manual llega
  // como opaqueredirect (o 401 desde nuestra propia comprobacion).
  if (res.type === 'opaqueredirect' || res.status === 401 || res.status === 403) {
    throw new SessionExpired('Tu sesión expiró.');
  }
  if (!res.ok) {
    let msg = `Error ${res.status}`;
    try { const j = await res.json(); if (j.detail) msg = typeof j.detail === 'string' ? j.detail : msg; } catch {}
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return res.status === 204 ? null : res.json();
}

function aviso(msg, kind = 'ok') {
  $aviso.replaceChildren();
  if (!msg) { $aviso.hidden = true; return; }
  $aviso.className = `aviso ${kind}`;
  if (msg instanceof SessionExpired) {
    $aviso.append('Tu sesión expiró. ', h('a', { href: location.pathname + location.hash, onclick: () => location.reload() }, 'entrar de nuevo'));
  } else {
    $aviso.append(msg instanceof Error ? msg.message : msg);
  }
  $aviso.hidden = false;
  if (kind === 'ok') setTimeout(() => { if ($aviso.textContent === msg) aviso(null); }, 6000);
}

// Aviso de exito que se muestra en la vista a la que se navega a continuacion.
function avisoTrasNavegar(msg) { flash = msg; }

const MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];
function fecha(iso) {
  if (!iso) return '';
  const d = new Date(iso.length <= 19 ? iso + 'Z' : iso);
  if (isNaN(d)) return iso.slice(0, 10);
  const s = `${String(d.getDate()).padStart(2, '0')} ${MESES[d.getMonth()]}`;
  return d.getFullYear() === new Date().getFullYear() ? s : `${s} ${d.getFullYear()}`;
}

const TIPO = { photo: '▣ foto', video: '▶ video', post: '§ escrito', note: '— nota' };

function setTop({ title, left = null, right = null }) {
  $title.replaceChildren(...(title ? [title] : ['javierfuenzam', h('span', { class: 'acc' }, '_')]));
  $topL.replaceChildren(...(left ? [left] : []));
  $topR.replaceChildren(...(right ? [right] : []));
}

function setTab(name) {
  document.querySelectorAll('.tabs a').forEach(a => {
    if (a.dataset.tab === name) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
}

// --- subida de archivos a R2 ----------------------------------------------------

function imageSize(file) {
  return new Promise(resolve => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve({ width: img.naturalWidth, height: img.naturalHeight }); };
    img.onerror = () => { URL.revokeObjectURL(url); resolve({ width: null, height: null }); };
    img.src = url;
  });
}

// Fecha de toma (EXIF DateTimeOriginal) de un JPEG, para prellenar el campo.
async function exifDate(file) {
  try {
    const buf = new DataView(await file.slice(0, 128 * 1024).arrayBuffer());
    if (buf.getUint16(0) !== 0xFFD8) return null;
    let off = 2;
    while (off + 4 < buf.byteLength) {
      const marker = buf.getUint16(off);
      const len = buf.getUint16(off + 2);
      if (marker === 0xFFE1 && buf.getUint32(off + 4) === 0x45786966) {
        const tiff = off + 10;
        const le = buf.getUint16(tiff) === 0x4949;
        const u16 = o => buf.getUint16(o, le);
        const u32 = o => buf.getUint32(o, le);
        const findTag = (ifd, tag) => {
          const n = u16(ifd);
          for (let i = 0; i < n; i++) {
            const e = ifd + 2 + i * 12;
            if (u16(e) === tag) return e;
          }
          return null;
        };
        const ifd0 = tiff + u32(tiff + 4);
        const exifPtr = findTag(ifd0, 0x8769);
        if (exifPtr === null) return null;
        const e = findTag(tiff + u32(exifPtr + 8), 0x9003);
        if (e === null) return null;
        const p = tiff + u32(e + 8);
        let s = '';
        for (let i = 0; i < 10; i++) s += String.fromCharCode(buf.getUint8(p + i));
        return /^\d{4}:\d{2}:\d{2}$/.test(s) ? s.replaceAll(':', '-') : null;
      }
      off += 2 + len;
    }
  } catch {}
  return null;
}

function putWithProgress(url, file, contentType, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    // El tipo va firmado en la URL: tiene que ser exactamente el que devolvio /upload-url.
    xhr.setRequestHeader('Content-Type', contentType);
    xhr.upload.onprogress = e => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onload = () => (xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(`R2 respondió ${xhr.status}`)));
    xhr.onerror = () => reject(new Error('Falló la subida a R2'));
    xhr.send(file);
  });
}

async function uploadFile(file, onProgress = () => {}) {
  const { key, url, content_type } = await api('/upload-url', { method: 'POST', body: { filename: file.name || 'foto.jpg', content_type: file.type } });
  await putWithProgress(url, file, content_type, onProgress);
  const dims = await imageSize(file);
  return { key, name: file.name, size: file.size, ...dims };
}

// --- componentes ----------------------------------------------------------------

function field(label, input, { opt = null, id = null } = {}) {
  const fid = id || input.id || `f-${Math.random().toString(36).slice(2, 8)}`;
  input.id = fid;
  return h('div', { class: 'field' }, h('label', { for: fid }, label, opt ? h('span', { class: 'opt' }, ` ${opt}`) : null), input);
}

function chipsInput(initial = []) {
  let tags = [...initial];
  const chips = h('div', { class: 'chips' });
  const input = h('input', { class: 'in', placeholder: '+ añadir etiqueta', 'aria-label': 'añadir etiqueta', autocapitalize: 'none', enterkeyhint: 'done' });
  const render = () => chips.replaceChildren(...tags.map(t => h('span', { class: 'chip' }, t,
    h('button', { type: 'button', 'aria-label': `quitar ${t}`, onclick: () => { tags = tags.filter(x => x !== t); render(); } }, '×'))));
  const add = () => {
    input.value.split(',').map(s => s.trim().toLowerCase()).filter(Boolean).forEach(t => { if (!tags.includes(t)) tags.push(t); });
    input.value = '';
    render();
  };
  input.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(); } });
  input.addEventListener('blur', add);
  render();
  return { el: h('div', { class: 'field' }, h('span', { class: 'lbl' }, 'etiquetas'), chips, input), get: () => { add(); return tags; } };
}

// Recordatorio del formato que acepta el sitio (JFM.formato en el sitio):
// notas, fotos, videos, la pestaña «página» y, con más bloques, los escritos.
const FORMATO = [
  ['**negrita**', () => h('strong', {}, 'negrita')],
  ['*cursiva* o _cursiva_', () => h('em', {}, 'cursiva')],
  ['~~tachado~~', () => h('del', {}, 'tachado')],
  ['==resaltado==', () => h('mark', {}, 'resaltado')],
  ['`código`', () => h('code', {}, 'código')],
  ['[texto](https://…)', () => h('a', { href: '#', onclick: e => e.preventDefault() }, 'texto')],
];
const FORMATO_ESCRITO = [
  ['## Subtítulo', () => h('strong', { style: 'font-size:17px' }, 'Subtítulo')],
  ['- uno\n- dos', () => h('ul', { style: 'margin:0;padding-left:18px' }, h('li', {}, 'uno'), h('li', {}, 'dos'))],
  ['1. uno\n2. dos', () => h('ol', { style: 'margin:0;padding-left:18px' }, h('li', {}, 'uno'), h('li', {}, 'dos'))],
  ['> una cita', () => h('blockquote', { style: 'margin:0;padding-left:8px;border-left:4px solid var(--fg)' }, 'una cita')],
  ['---', () => h('hr', { style: 'border:none;border-top:2px solid var(--fg);margin:8px 0' })],
  ['![texto](https://…)', () => h('span', {}, 'una imagen (botón ▣)')],
  ['cada línea', () => h('span', {}, 'un párrafo')],
];

function tablaFormato(escrito = false) {
  const filas = escrito ? [...FORMATO, ...FORMATO_ESCRITO] : FORMATO;
  return h('table', { class: 'formato' },
    h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'escribes'), h('th', { scope: 'col' }, 'sale'))),
    h('tbody', {}, filas.map(([md, sale]) => h('tr', {},
      h('td', {}, h('code', { style: 'white-space:pre' }, md)), h('td', {}, sale())))));
}

// Botón «md» de la barra de arriba: abre la tabla en un modal, en cualquier vista.
function abrirFormato() {
  const dlg = document.getElementById('dlg-md');
  const cerrar = () => (dlg.close ? dlg.close() : dlg.removeAttribute('open'));
  dlg.replaceChildren(h('div', { class: 'modal-body' },
    h('div', { class: 'modal-top' },
      h('h2', { id: 'dlg-md-t' }, 'Formato de los textos'),
      h('button', { type: 'button', class: 'btn', 'aria-label': 'cerrar', onclick: cerrar }, '×')),
    h('p', { class: 'hint' }, 'Notas, descripciones de fotos y videos, y la pestaña «página» aceptan las primeras seis filas. Los escritos aceptan todas.'),
    tablaFormato(true),
    h('p', { class: 'hint' }, 'Sin formato (texto tal cual): títulos, álbumes, etiquetas y las respuestas del libro de visitas.')));
  if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');
}
document.getElementById('btn-md').addEventListener('click', abrirFormato);
// Tocar fuera del contenido (el fondo) también cierra.
document.getElementById('dlg-md').addEventListener('click', e => { if (e.target === e.currentTarget && e.currentTarget.close) e.currentTarget.close(); });

function avisoSwitch(on) {
  let state = on;
  const btn = h('button', { type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(state) },
    h('span', { class: 'knob', 'aria-hidden': 'true' }),
    h('span', {}, h('strong', {}, 'avisar a los suscriptores'), h('br'), h('small', {}, 'Si no, sale en el próximo correo, en «también subí».')));
  btn.addEventListener('click', () => { state = !state; btn.setAttribute('aria-checked', String(state)); });
  return { el: btn, get: () => state };
}

async function busy(btn, label, fn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = label;
  try { return await fn(); } finally { btn.disabled = false; btn.textContent = old; }
}

// --- inicio ---------------------------------------------------------------------

function groupFeed(items) {
  // Un lote de fotos subido junto (mismo album, mismo minuto) se ve como una fila.
  const out = [];
  for (const it of items) {
    const prev = out[out.length - 1];
    if (prev && it.kind === 'photo' && prev.kind === 'photo' && prev.album_name === it.album_name
        && (prev.date || '').slice(0, 16) === (it.date || '').slice(0, 16)) {
      prev.group.push(it);
      continue;
    }
    out.push({ ...it, group: [it] });
  }
  return out;
}

function editHref(it) {
  if (it.kind === 'post') return `#publicar/escrito/${it.id}`;
  if (it.kind === 'note') return `#publicar/nota/${it.id}`;
  return `#editar/${it.id}`; // fotos y videos
}

// Seleccion para acciones en lote: claves "kind:id". Las casillas solo se ven
// en modo seleccion (clase .selecting en la vista).
function seleccion() {
  const keys = new Set();
  return { keys, onchange: () => {} };
}

function feedRow(it, sub, sel) {
  const group = it.group || [it];
  const n = group.length;
  const tipo = it.kind === 'photo' && n > 1 ? '▣ fotos' : (TIPO[it.kind] || it.kind);
  let titulo = it.title || (it.kind === 'photo' ? 'foto sin título' : 'sin título');
  if (it.kind === 'photo' && n > 1) titulo = `${n} fotos${it.album_name ? ` en ${it.album_name}` : ''}`;
  if (it.kind === 'note' && titulo.length > 80) titulo = titulo.slice(0, 80) + '…';
  const li = h('li', {});
  const parts = [];
  if (sel) {
    const keys = group.map(g => `${g.kind}:${g.id}`);
    const cb = h('input', { type: 'checkbox', class: 'pick', 'aria-label': `seleccionar ${titulo}`, checked: keys.every(k => sel.keys.has(k)) });
    cb.addEventListener('change', () => { keys.forEach(k => (cb.checked ? sel.keys.add(k) : sel.keys.delete(k))); sel.onchange(); });
    parts.push(cb);
  }
  parts.push(h('div', { style: 'min-width:0;flex:1' },
    h('div', { class: 'meta' }, `${fecha(it.date)} · ${tipo}`),
    h('div', { class: 't' }, titulo),
    sub ? h('div', { class: 'meta' }, sub) : null));
  if (n > 1) {
    // Un lote de fotos: se despliega para editar cada una.
    let abierto = null;
    const ver = h('button', { type: 'button', class: 'btn', 'aria-expanded': 'false' }, `ver ${n}`);
    ver.addEventListener('click', () => {
      if (abierto) { abierto.remove(); abierto = null; }
      else {
        abierto = h('li', { class: 'sub' }, h('ul', { class: 'list sub' }, group.map(g => feedRow({ ...g, group: [g] }, sub, sel))));
        li.after(abierto);
      }
      ver.setAttribute('aria-expanded', String(!!abierto));
      ver.textContent = abierto ? 'cerrar' : `ver ${n}`;
    });
    parts.push(ver);
  } else {
    parts.push(h('a', { class: 'btn', href: editHref(it) }, 'editar'));
  }
  li.append(...parts);
  return li;
}

async function accionLote(sel, action, btn) {
  const entries = [], notes = [];
  for (const k of sel.keys) {
    const [kind, id] = k.split(':');
    (kind === 'note' ? notes : entries).push(Number(id));
  }
  const n = entries.length + notes.length;
  if (!n) return aviso('No hay nada seleccionado.', 'err');
  if (action === 'delete' && !confirm(`¿Borrar ${n} ${n === 1 ? 'publicación' : 'publicaciones'}? Se borran también sus archivos. No se puede deshacer.`)) return;
  await busy(btn, '…', async () => {
    try {
      await api('/app/api/entries/bulk', { method: 'POST', body: { action, entries, notes } });
      const hecho = { publish: ['publicada', 'publicadas'], draft: ['pasada a borrador', 'pasadas a borrador'], delete: ['borrada', 'borradas'] }[action][n === 1 ? 0 : 1];
      avisoTrasNavegar(`${n} ${n === 1 ? 'publicación' : 'publicaciones'} ${hecho}.`);
      route();
    } catch (e) { aviso(e, 'err'); }
  });
}

async function viewInicio() {
  setTab('inicio');
  const sel = seleccion();
  const cuenta = h('span', { class: 'cuenta' }, '0');
  const barra = h('div', { class: 'bulkbar', hidden: true },
    h('div', { class: 'hint' }, cuenta, ' seleccionadas'),
    h('div', { class: 'row' },
      h('button', { type: 'button', class: 'btn dark', onclick: e => accionLote(sel, 'publish', e.currentTarget) }, 'publicar'),
      h('button', { type: 'button', class: 'btn', onclick: e => accionLote(sel, 'draft', e.currentTarget) }, 'a borrador'),
      h('button', { type: 'button', class: 'btn danger', onclick: e => accionLote(sel, 'delete', e.currentTarget) }, 'borrar')));
  sel.onchange = () => { cuenta.textContent = String(sel.keys.size); };
  const modo = h('button', { type: 'button', class: 'link' }, 'seleccionar');
  modo.addEventListener('click', () => {
    const on = !$view.classList.contains('selecting');
    $view.classList.toggle('selecting', on);
    barra.hidden = !on;
    modo.textContent = on ? 'listo' : 'seleccionar';
    if (!on) { sel.keys.clear(); $view.querySelectorAll('.pick').forEach(c => { c.checked = false; }); sel.onchange(); }
  });
  setTop({ left: modo, right: h('a', { href: SITE, target: '_blank', rel: 'noopener', 'aria-label': 'ver la página' }, 'ver ↗') });
  const banner = h('a', { class: 'banner', href: '#visitas', hidden: true });
  const stats = h('div', { class: 'stats', hidden: true });
  const drafts = h('ul', { class: 'list' });
  const pub = h('ul', { class: 'list' });
  const more = h('button', { class: 'more', type: 'button', hidden: true }, 'ver todo lo publicado');
  $view.replaceChildren(
    h('a', { class: 'big', href: '#publicar' }, '+ publicar algo'),
    banner, stats,
    h('h2', { class: 'sec' }, 'BORRADORES'), drafts,
    h('h2', { class: 'sec' }, 'PUBLICADO'), pub, more, barra);

  refreshBadge().then(n => {
    if (!n) return;
    banner.replaceChildren(h('strong', {}, `${n} ${n === 1 ? 'firma nueva' : 'firmas nuevas'}`),
      ` en el libro de visitas ${n === 1 ? 'espera' : 'esperan'} que la${n === 1 ? '' : 's'} leas →`);
    banner.hidden = false;
  });

  api('/app/api/newsletter/stats').then(s => {
    stats.replaceChildren(
      h('div', {}, h('div', { class: 'k' }, 'suscriptores'), h('div', { class: 'v' }, String(s.subscribers ?? '—'))),
      h('div', {}, h('div', { class: 'k' }, 'último correo'), h('div', { class: 'v' }, s.last_sent_at ? fecha(s.last_sent_at) : '—')));
    stats.hidden = false;
  }).catch(() => {}); // sin newsletter desplegado: no se muestra

  try {
    const d = await api('/app/api/feed?status=draft&limit=50');
    drafts.replaceChildren(...(d.items.length
      ? groupFeed(d.items).map(it => feedRow(it, 'sin publicar', sel))
      : [h('li', {}, h('p', { class: 'empty' }, 'No hay borradores.'))]));
  } catch (e) { aviso(e, 'err'); }

  let offset = 0;
  const LIMIT = 30;
  const loadPub = async () => {
    const p = await api(`/app/api/feed?status=published&limit=${LIMIT}&offset=${offset}`);
    offset += p.items.length;
    if (offset === p.items.length && !p.items.length) pub.replaceChildren(h('li', {}, h('p', { class: 'empty' }, 'Todavía no hay nada publicado.')));
    else pub.append(...groupFeed(p.items).map(it => feedRow(it, null, sel)));
    more.hidden = p.items.length < LIMIT;
  };
  more.addEventListener('click', () => busy(more, 'cargando…', loadPub).catch(e => aviso(e, 'err')));
  try { await loadPub(); } catch (e) { aviso(e, 'err'); }
}

// --- publicar --------------------------------------------------------------------

const TIPOS = [['fotos', '▣ fotos'], ['video', '▶ video'], ['nota', '— nota'], ['escrito', '§ escrito']];
const AVISO_DEFECTO = { fotos: true, video: true, nota: false, escrito: true };

async function viewPublicar(tipo = 'fotos', id = null) {
  // /ahora se edita entero en la pestaña «página» (la portada toma de ahí su lista).
  if (tipo === 'ahora') { location.hash = '#pagina'; return; }
  setTab('publicar');
  setTop({
    title: id ? 'Editar' : 'Publicar',
    left: h('a', { href: '#inicio' }, 'cancelar'),
  });
  const seg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Qué vas a publicar' },
    TIPOS.map(([k, label]) => h('button', {
      type: 'button', 'aria-pressed': String(k === tipo), disabled: id && k !== tipo,
      onclick: () => { if (k !== tipo) location.hash = `#publicar/${k}`; },
    }, label)));
  const body = h('div', { style: 'display:flex;flex-direction:column;gap:18px' });
  $view.replaceChildren(seg, body);
  const forms = { fotos: formFotos, video: formVideo, nota: formNota, escrito: formEscrito };
  await (forms[tipo] || formFotos)(body, id);
}

async function formFotos(root) {
  let items = []; // {file, url, title, description, tags}
  let detalles = false; // vista de lista con descripción y etiquetas por foto
  let albumes = [];
  const grid = h('div', { class: 'grid3' });
  const count = h('div', { class: 'lbl', style: 'font-weight:700;font-size:14px' }, 'fotos (0)');
  const camera = h('input', { type: 'file', accept: 'image/*', capture: 'environment', id: 'f-cam' });
  const gallery = h('input', { type: 'file', accept: 'image/*', multiple: true, id: 'f-gal' });
  const fechaIn = h('input', { class: 'in', type: 'date', id: 'f-fecha' });
  const album = h('select', { class: 'in', id: 'f-album' });
  const albumNuevo = h('input', { class: 'in', placeholder: 'nombre del álbum nuevo', 'aria-label': 'nombre del álbum nuevo', hidden: true });
  const texto = h('textarea', { class: 'in', rows: 3, placeholder: 'algo sobre estas fotos' });
  const camara = h('input', { class: 'in', autocomplete: 'off' });
  const pelicula = h('input', { class: 'in', autocomplete: 'off', placeholder: 'vacío si es digital' });
  const tags = chipsInput();
  const analoga = interruptor('analógicas', 'Fotos de película. Se marca solo si escribes la película.', false, () => {});
  const sw = avisoSwitch(AVISO_DEFECTO.fotos);
  const borrador = h('button', { type: 'button', class: 'btn', style: 'min-height:48px;font-weight:700' }, 'guardar como borrador');
  const go = h('button', { type: 'button', class: 'go' }, 'publicar →');
  const verDetalles = h('button', { type: 'button', class: 'link-btn' }, 'descripción y etiquetas por foto');
  verDetalles.addEventListener('click', () => { detalles = !detalles; render(); });

  const filaDetalle = (it, i) => {
    const inp = (key, attrs, tag = 'input') => {
      const el = h(tag, { class: 'in', value: it[key] || '', ...attrs });
      el.addEventListener('input', () => { it[key] = el.value; });
      return el;
    };
    it.bar = h('div', { class: 'bar' });
    return h('div', { class: 'detalle' },
      h('div', { class: 'thumb' },
        h('img', { src: it.url, alt: it.title || `foto ${i + 1}` }),
        h('button', { type: 'button', class: 'x', 'aria-label': `quitar ${it.title || `foto ${i + 1}`}`, onclick: () => { URL.revokeObjectURL(it.url); items.splice(i, 1); render(); } }, '×'),
        it.bar),
      h('div', { style: 'display:flex;flex-direction:column;gap:6px;min-width:0' },
        inp('title', { placeholder: 'título', 'aria-label': `título de la foto ${i + 1}`, maxlength: 200 }),
        inp('description', { rows: 2, placeholder: 'descripción (si no, la del lote)', 'aria-label': `descripción de la foto ${i + 1}`, maxlength: 4000 }, 'textarea'),
        inp('tags', { placeholder: 'etiquetas propias, con coma', 'aria-label': `etiquetas de la foto ${i + 1}`, autocapitalize: 'none' })));
  };

  const render = () => {
    count.textContent = `fotos (${items.length})`;
    verDetalles.textContent = detalles ? 'volver a la cuadrícula' : 'descripción y etiquetas por foto';
    verDetalles.hidden = items.length === 0;
    grid.className = detalles ? 'detalles' : 'grid3';
    if (detalles) {
      grid.replaceChildren(...items.map(filaDetalle),
        h('div', { class: 'adders', style: 'grid-template-columns:1fr 1fr;grid-template-rows:none;min-height:56px' },
          h('label', { for: 'f-cam' }, '+ cámara'), camera,
          h('label', { for: 'f-gal' }, '+ galería'), gallery));
      return;
    }
    grid.replaceChildren(
      ...items.map((it, i) => {
        const title = h('input', { value: it.title, 'aria-label': `título de la foto ${i + 1}`, placeholder: 'título' });
        title.addEventListener('input', () => { it.title = title.value; });
        it.bar = h('div', { class: 'bar' });
        return h('div', { class: 'thumb' },
          h('img', { src: it.url, alt: it.title || `foto ${i + 1}` }),
          h('button', { type: 'button', class: 'x', 'aria-label': `quitar ${it.title || `foto ${i + 1}`}`, onclick: () => { URL.revokeObjectURL(it.url); items.splice(i, 1); render(); } }, '×'),
          it.bar, title);
      }),
      h('div', { class: 'adders' },
        h('label', { for: 'f-cam' }, '+ cámara'), camera,
        h('label', { for: 'f-gal' }, '+ galería'), gallery));
  };
  const addFiles = async files => {
    for (const file of files) {
      items.push({ file, url: URL.createObjectURL(file), title: '', description: '', tags: '' });
      if (!fechaIn.value) { const d = await exifDate(file); if (d) fechaIn.value = d; }
    }
    render();
  };
  camera.addEventListener('change', () => { addFiles([...camera.files]); camera.value = ''; });
  gallery.addEventListener('change', () => { addFiles([...gallery.files]); gallery.value = ''; });
  album.addEventListener('change', () => { albumNuevo.hidden = album.value !== '__nuevo'; if (!albumNuevo.hidden) albumNuevo.focus(); });

  root.replaceChildren(
    h('div', { style: 'display:flex;flex-direction:column;gap:6px' }, h('div', { style: 'display:flex;justify-content:space-between;align-items:center;gap:8px' }, count, verDetalles), grid),
    h('div', { class: 'field' }, h('label', { for: 'f-album' }, 'álbum'), album, albumNuevo),
    field('texto', texto, { opt: '(opcional)' }),
    tags.el,
    h('div', { class: 'two' }, field('cámara', camara), field('película', pelicula)),
    analoga.el,
    field('cuándo la tomaste', fechaIn),
    h('div', { class: 'footer' }, sw.el, borrador, go));
  render();

  leaving = () => items.length > 0;

  try {
    albumes = (await api('/app/api/albums')).items;
  } catch (e) { aviso(e, 'err'); }
  const ultimo = localStorage.getItem('app:ultimo-album');
  album.replaceChildren(
    ...albumes.map(a => h('option', { value: a.name, selected: a.name === ultimo }, a.name)),
    h('option', { value: '__nuevo' }, '+ álbum nuevo…'),
    h('option', { value: '', selected: !albumes.some(a => a.name === ultimo) && !albumes.length }, 'sin álbum'));
  camara.value = localStorage.getItem('app:ultima-camara') || '';
  pelicula.value = localStorage.getItem('app:ultima-pelicula') || '';

  const guardar = async (status, btn) => {
    if (!items.length) return aviso('Agrega al menos una foto.', 'err');
    const albumName = album.value === '__nuevo' ? albumNuevo.value.trim() : album.value;
    if (album.value === '__nuevo' && !albumName) return aviso('Ponle nombre al álbum nuevo.', 'err');
    const label = btn.textContent;
    go.disabled = borrador.disabled = true;
    try {
      const files = [];
      for (let i = 0; i < items.length; i++) {
        const it = items[i];
        btn.textContent = `subiendo ${i + 1}/${items.length}…`;
        const up = it.uploaded || await uploadFile(it.file, p => { it.bar.style.width = `${Math.round(p * 100)}%`; });
        it.uploaded = up; // si algo falla despues, no se vuelve a subir
        files.push({ ...up, title: it.title.trim() || null, description: it.description.trim() || null,
          tags: it.tags.split(',').map(t => t.trim().toLowerCase()).filter(Boolean) });
      }
      btn.textContent = 'guardando…';
      const r = await api('/app/api/photos', { method: 'POST', body: {
        files, album: albumName || null, text: texto.value, tags: tags.get(),
        camera_model: camara.value, film_stock: pelicula.value, is_analog: analoga.get(),
        taken_at: fechaIn.value || null, status, notify: status === 'published' && sw.get(),
      } });
      localStorage.setItem('app:ultimo-album', albumName || '');
      localStorage.setItem('app:ultima-camara', camara.value);
      localStorage.setItem('app:ultima-pelicula', pelicula.value);
      items.forEach(it => URL.revokeObjectURL(it.url));
      items = [];
      leaving = null;
      albumesCache = null;
      const n = r.ids.length;
      avisoTrasNavegar(status === 'draft'
        ? `${n === 1 ? 'Foto guardada' : `${n} fotos guardadas`} como borrador.`
        : `Publicadas ${n} ${n === 1 ? 'foto' : 'fotos'}${r.notified ? ', y se avisó a los suscriptores' : ''}.`);
      location.hash = '#inicio';
    } catch (e) {
      aviso(e, 'err');
    } finally {
      go.disabled = borrador.disabled = false;
      btn.textContent = label;
    }
  };
  go.addEventListener('click', () => guardar('published', go));
  borrador.addEventListener('click', () => guardar('draft', borrador));
}

async function formNota(root, id) {
  const txt = h('textarea', { class: 'in', rows: 7, style: 'font-size:18px', placeholder: 'algo corto: qué estás leyendo, escuchando o pensando', maxlength: MAX_NOTE + 50 });
  const counter = h('span', { class: 'counter' }, `0 / ${MAX_NOTE}`);
  const fileIn = h('input', { type: 'file', accept: 'image/*', class: 'vh', id: 'f-nota-foto' });
  const preview = h('div', {});
  const sw = avisoSwitch(AVISO_DEFECTO.nota);
  const go = h('button', { type: 'button', class: 'go' }, id ? 'guardar →' : 'publicar →');
  let foto = null;     // File nuevo
  let actual = null;   // {key,width,height,url} ya guardado
  const update = () => {
    const n = txt.value.length;
    counter.textContent = `${n} / ${MAX_NOTE}`;
    counter.classList.toggle('over', n > MAX_NOTE);
  };
  const renderFoto = () => {
    const src = foto ? URL.createObjectURL(foto) : actual?.url;
    preview.replaceChildren(src ? h('div', { class: 'thumb', style: 'width:33%' },
      h('img', { src, alt: 'foto adjunta' }),
      h('button', { type: 'button', class: 'x', 'aria-label': 'quitar foto', onclick: () => { foto = null; actual = null; renderFoto(); } }, '×')) : '');
  };
  txt.addEventListener('input', update);
  fileIn.addEventListener('change', () => { foto = fileIn.files[0] || null; fileIn.value = ''; renderFoto(); });

  const borrar = id ? h('button', { type: 'button', class: 'btn danger', onclick: async () => {
    if (!confirm('¿Borrar esta nota? No se puede deshacer.')) return;
    try { await api(`/app/api/notes/${id}`, { method: 'DELETE' }); leaving = null; avisoTrasNavegar('Nota borrada.'); location.hash = '#inicio'; }
    catch (e) { aviso(e, 'err'); }
  } }, 'borrar nota') : null;

  root.replaceChildren(
    field('nota', txt),
    h('div', { style: 'display:flex;justify-content:space-between;align-items:center;font-size:14px;margin-top:-8px' },
      h('label', { for: 'f-nota-foto', class: 'btn', style: 'display:inline-flex;align-items:center' }, '+ adjuntar foto'), fileIn, counter),
    preview,
    h('div', { class: 'footer' }, id ? null : sw.el, go, borrar));

  if (id) {
    try {
      const n = await api(`/app/api/notes/${id}`);
      txt.value = n.body;
      if (n.file_path) actual = { key: n.file_path, width: n.width, height: n.height, url: n.url };
      update(); renderFoto();
    } catch (e) { aviso(e, 'err'); }
  }
  leaving = () => !id && txt.value.trim().length > 0;

  go.addEventListener('click', async () => {
    const body = txt.value.trim();
    if (!body) return aviso('La nota está vacía.', 'err');
    if (body.length > MAX_NOTE) return aviso(`Máximo ${MAX_NOTE} caracteres.`, 'err');
    await busy(go, 'guardando…', async () => {
      try {
        let file = actual ? { key: actual.key, width: actual.width, height: actual.height } : null;
        if (foto) { go.textContent = 'subiendo foto…'; file = await uploadFile(foto); }
        const payload = { body, file, status: 'published', notify: sw.get() };
        const r = id
          ? await api(`/app/api/notes/${id}`, { method: 'PUT', body: payload })
          : await api('/app/api/notes', { method: 'POST', body: payload });
        leaving = null;
        avisoTrasNavegar(id ? 'Nota guardada.' : `Nota publicada${r.notified ? ', y se avisó a los suscriptores' : ''}.`);
        location.hash = '#inicio';
      } catch (e) { aviso(e, 'err'); }
    });
  });
  txt.focus();
}

function mdTool(ta, kind) {
  const [s, e] = [ta.selectionStart, ta.selectionEnd];
  const sel = ta.value.slice(s, e);
  let ins, caret;
  if (kind === 'b') { ins = `**${sel || 'negrita'}**`; caret = sel ? null : [s + 2, s + 9]; }
  else if (kind === 'i') { ins = `*${sel || 'cursiva'}*`; caret = sel ? null : [s + 1, s + 8]; }
  else if (kind === 's') { ins = `~~${sel || 'tachado'}~~`; caret = sel ? null : [s + 2, s + 9]; }
  else if (kind === 'h') { const nl = s > 0 && ta.value[s - 1] !== '\n' ? '\n\n' : ''; ins = `${nl}## ${sel || 'Subtítulo'}\n`; caret = sel ? null : [s + nl.length + 3, s + nl.length + 12]; }
  else if (kind === 'a') {
    const url = prompt('Dirección del enlace', 'https://');
    if (!url || url === 'https://') return;
    ins = `[${sel || 'texto'}](${url})`;
    caret = sel ? null : [s + 1, s + 6];
  }
  ta.setRangeText(ins, s, e, 'end');
  if (caret) ta.setSelectionRange(...caret);
  ta.focus();
  ta.dispatchEvent(new Event('input'));
}

async function formEscrito(root, id) {
  const titulo = h('input', { class: 'in', style: 'font-size:20px;font-weight:700', placeholder: 'título' });
  const ta = h('textarea', { class: 'in serif', rows: 14, placeholder: 'Escribe aquí. Acepta Markdown.' });
  const tagsIn = h('input', { class: 'in', placeholder: 'separadas por coma', autocapitalize: 'none' });
  const slugIn = h('input', { class: 'in', placeholder: 'se arma sola con el título', autocapitalize: 'none', autocomplete: 'off' });
  let slugTocado = false;
  slugIn.addEventListener('input', () => { slugTocado = true; });
  const fotoIn = h('input', { type: 'file', accept: 'image/*', class: 'vh', id: 'f-esc-foto' });
  const sw = avisoSwitch(AVISO_DEFECTO.escrito);
  const borrador = h('button', { type: 'button', class: 'btn', style: 'min-height:48px;font-weight:700' }, 'guardar como borrador');
  const go = h('button', { type: 'button', class: 'go' }, 'publicar →');
  let publicado = false;
  let dirty = false;

  const tool = (label, aria, kind, style = '') => h('button', { type: 'button', 'aria-label': aria, style, onclick: () => mdTool(ta, kind) }, label);
  const toolbar = h('div', { class: 'toolbar', role: 'toolbar', 'aria-label': 'Formato' },
    tool('B', 'negrita', 'b', 'font-weight:700'), tool('I', 'cursiva', 'i', 'font-style:italic'),
    tool('S', 'tachado', 's', 'text-decoration:line-through'),
    tool('§', 'subtítulo', 'h'), tool('↗', 'enlace', 'a'),
    h('label', { for: 'f-esc-foto', 'aria-label': 'insertar foto', style: 'flex:1;display:flex;align-items:center;justify-content:center;border-left:2px solid var(--fg);cursor:pointer;min-height:44px' }, '▣'));
  fotoIn.addEventListener('change', async () => {
    const file = fotoIn.files[0];
    fotoIn.value = '';
    if (!file) return;
    const pos = ta.selectionEnd;
    const marca = `![subiendo ${file.name}…]()`;
    ta.setRangeText(`\n${marca}\n`, pos, pos, 'end');
    try {
      const up = await uploadFile(file);
      const url = me?.media_base ? `${me.media_base}/${up.key}` : up.key;
      ta.value = ta.value.replace(marca, `![](${url})`);
    } catch (e) {
      ta.value = ta.value.replace(`\n${marca}\n`, '');
      aviso(e, 'err');
    }
    ta.dispatchEvent(new Event('input'));
  });

  // Respaldo local mientras escribe, por si se cierra la app sin guardar.
  const respaldo = () => {
    dirty = true;
    localStorage.setItem(DRAFT_KEY, JSON.stringify({ id, title: titulo.value, body: ta.value, tags: tagsIn.value, at: Date.now() }));
  };
  [titulo, ta, tagsIn].forEach(el => el.addEventListener('input', respaldo));

  root.replaceChildren(
    field('título', titulo),
    h('div', { class: 'field' }, h('label', { for: 'f-esc-txt' }, 'texto'), toolbar, Object.assign(ta, { id: 'f-esc-txt' }), fotoIn),
    field('etiquetas', tagsIn),
    field('dirección', slugIn, { opt: '(opcional)' }),
    borrador,
    h('div', { class: 'footer' }, sw.el, go, id ? h('button', { type: 'button', class: 'btn danger', onclick: async ev => {
      if (!confirm('¿Borrar este escrito? No se puede deshacer.')) return;
      await busy(ev.currentTarget, 'borrando…', async () => {
        try {
          await api(`/app/api/entries/${id}`, { method: 'DELETE' });
          localStorage.removeItem(DRAFT_KEY);
          dirty = false;
          leaving = null;
          avisoTrasNavegar('Escrito borrado.');
          location.hash = '#inicio';
        } catch (e) { aviso(e, 'err'); }
      });
    } }, 'borrar escrito') : null));

  if (id) {
    try {
      const p = await api(`/app/api/posts/${id}`);
      titulo.value = p.title || '';
      ta.value = p.body || '';
      tagsIn.value = (p.tags || []).join(', ');
      slugIn.value = p.slug || '';
      publicado = p.status === 'published';
      if (publicado) {
        sw.el.hidden = true;
        borrador.textContent = 'pasar a borrador';
        go.textContent = 'guardar →';
        root.prepend(h('p', { class: 'hint' }, 'Publicado el ', fecha(p.published_at), '. ', h('a', { href: `${SITE}/escrito.html?slug=${encodeURIComponent(p.slug)}`, target: '_blank', rel: 'noopener' }, 'verlo en la página ↗')));
      }
    } catch (e) { aviso(e, 'err'); }
  }
  // Recupera lo que quedo sin guardar de este mismo escrito (o de uno nuevo).
  try {
    const r = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null');
    if (r && (r.id ?? null) === (id ?? null) && (r.body !== ta.value || r.title !== titulo.value) && (r.body || r.title)) {
      const usar = h('button', { type: 'button', class: 'btn', onclick: () => {
        titulo.value = r.title; ta.value = r.body; tagsIn.value = r.tags; nota.remove(); dirty = true;
      } }, 'recuperar');
      const nota = h('div', { class: 'aviso ok', style: 'margin:0' }, `Hay una versión sin guardar de hace ${Math.max(1, Math.round((Date.now() - r.at) / 60000))} min. `, usar);
      root.prepend(nota);
    }
  } catch {}
  leaving = () => dirty;

  const guardar = async (status, btn) => {
    if (!titulo.value.trim()) return aviso('El escrito necesita título.', 'err');
    await busy(btn, 'guardando…', async () => {
      try {
        const payload = { title: titulo.value, body: ta.value, tags: tagsIn.value, status, notify: sw.get() };
        if (slugTocado && slugIn.value.trim()) payload.slug = slugIn.value;
        const r = id
          ? await api(`/app/api/posts/${id}`, { method: 'PUT', body: payload })
          : await api('/app/api/posts', { method: 'POST', body: payload });
        localStorage.removeItem(DRAFT_KEY);
        dirty = false;
        leaving = null;
        if (status === 'draft') {
          avisoTrasNavegar('Borrador guardado.');
          if (!id) location.hash = `#publicar/escrito/${r.id}`;
          else location.hash = '#inicio';
        } else {
          avisoTrasNavegar(publicado ? 'Escrito guardado.' : `Escrito publicado${r.notified ? ', y se avisó a los suscriptores' : ''}.`);
          location.hash = '#inicio';
        }
      } catch (e) { aviso(e, 'err'); }
    });
  };
  borrador.addEventListener('click', () => guardar('draft', borrador));
  go.addEventListener('click', () => guardar('published', go));
}


// --- álbum con sugerencias -----------------------------------------------------

let albumesCache = null;
async function albumInput(value = '') {
  const id = `albumes-${Math.random().toString(36).slice(2, 8)}`;
  const input = h('input', { class: 'in', list: id, value: value || '', placeholder: 'sin álbum', autocomplete: 'off' });
  const list = h('datalist', { id });
  try {
    albumesCache = albumesCache || (await api('/app/api/albums')).items;
    list.replaceChildren(...albumesCache.map(a => h('option', { value: a.name })));
  } catch {}
  return { el: h('div', { class: 'field' }, h('label', { for: input.id = `f-${id}` }, 'álbum'), input, list), get: () => input.value.trim() };
}

// --- editar una foto o un video -------------------------------------------------
// Lo mismo que /editar/{id} del panel: todos los campos, publicar o pasar a
// borrador, y borrar (con el archivo en R2).

async function viewEditar(id) {
  setTab('inicio');
  setTop({ title: 'Editar', left: h('a', { href: '#inicio' }, 'volver') });
  $view.replaceChildren(h('p', { class: 'hint' }, 'Cargando…'));
  let e;
  try { e = await api(`/app/api/entries/${id}`); }
  catch (err) { $view.replaceChildren(); aviso(err, 'err'); return; }
  if (e.type === 'post') { location.hash = `#publicar/escrito/${id}`; return; }

  let dirty = false;
  const marca = () => { dirty = true; };
  const esVideo = e.type === 'video';
  const media = !e.url ? null : esVideo
    ? h('video', { src: e.url, controls: true, preload: 'metadata', playsinline: true, style: 'width:100%;border:2px solid var(--fg);display:block' })
    : h('img', { src: e.url, alt: e.title || 'foto', style: 'width:100%;border:2px solid var(--fg);display:block' });
  const titulo = h('input', { class: 'in', value: e.title || '', maxlength: 200 });
  const desc = h('textarea', { class: 'in', rows: 3, value: e.description || '', maxlength: 4000 });
  const album = await albumInput(e.album_name);
  const tags = chipsInput(e.tags || []);
  const camara = h('input', { class: 'in', value: e.camera_model || '', autocomplete: 'off' });
  const pelicula = h('input', { class: 'in', value: e.film_stock || '', autocomplete: 'off', placeholder: 'vacío si es digital' });
  const analoga = interruptor(esVideo ? 'analógico' : 'analógica', 'Se marca sola si escribes la película.', !!e.is_analog, marca);
  const fechaIn = h('input', { class: 'in', type: 'date', value: (e.taken_at || '').slice(0, 10) });
  const slug = h('input', { class: 'in', value: e.slug || '', autocapitalize: 'none', autocomplete: 'off' });
  const publicada = interruptor(esVideo ? 'publicado' : 'publicada', 'Si lo apagas, pasa a borrador y no se ve en la página.', e.status === 'published', () => {
    marca();
    sw.el.hidden = !(publicada.get() && e.status !== 'published');
  });
  const sw = avisoSwitch(true);
  sw.el.hidden = true;
  const go = h('button', { type: 'button', class: 'go' }, 'guardar →');
  const borrar = h('button', { type: 'button', class: 'btn danger' }, esVideo ? 'borrar video' : 'borrar foto');

  const form = h('div', { style: 'display:flex;flex-direction:column;gap:18px' },
    media,
    e.status === 'published' && e.slug
      ? h('p', { class: 'hint' }, 'Publicada el ', fecha(e.published_at), '. ', h('a', { href: `${SITE}/foto.html?slug=${encodeURIComponent(e.slug)}`, target: '_blank', rel: 'noopener' }, 'verla en la página ↗'))
      : h('p', { class: 'hint' }, 'Borrador: todavía no sale en la página.'),
    field('título', titulo),
    field('descripción', desc, { opt: '(opcional)' }),
    album.el,
    tags.el,
    h('div', { class: 'two' }, field('cámara', camara), field('película', pelicula)),
    analoga.el,
    field('cuándo la tomaste', fechaIn),
    field('dirección', slug, { opt: '(la parte final del enlace)' }),
    h('div', { class: 'footer' }, publicada.el, sw.el, go, borrar));
  form.addEventListener('input', marca);
  form.addEventListener('change', marca);
  $view.replaceChildren(form);
  leaving = () => dirty;

  go.addEventListener('click', () => busy(go, 'guardando…', async () => {
    try {
      const r = await api(`/app/api/entries/${id}`, { method: 'PUT', body: {
        title: titulo.value, description: desc.value, album: album.get(), tags: tags.get(),
        camera_model: camara.value, film_stock: pelicula.value, is_analog: analoga.get(),
        taken_at: fechaIn.value || null, slug: slug.value,
        status: publicada.get() ? 'published' : 'draft', notify: !sw.el.hidden && sw.get(),
      } });
      dirty = false;
      leaving = null;
      albumesCache = null;
      avisoTrasNavegar(`Guardado${r.notified ? ', y se avisó a los suscriptores' : ''}.`);
      location.hash = '#inicio';
    } catch (err) { aviso(err, 'err'); }
  }));
  borrar.addEventListener('click', async () => {
    if (!confirm(`¿Borrar ${esVideo ? 'este video' : 'esta foto'}? Se borra también el archivo. No se puede deshacer.`)) return;
    await busy(borrar, 'borrando…', async () => {
      try {
        await api(`/app/api/entries/${id}`, { method: 'DELETE' });
        leaving = null;
        avisoTrasNavegar(esVideo ? 'Video borrado.' : 'Foto borrada.');
        location.hash = '#inicio';
      } catch (err) { aviso(err, 'err'); }
    });
  });
}

// --- subir un video ---------------------------------------------------------------

function videoMeta(file) {
  return new Promise(resolve => {
    const url = URL.createObjectURL(file);
    const v = document.createElement('video');
    v.preload = 'metadata';
    v.onloadedmetadata = () => {
      resolve({ width: v.videoWidth || null, height: v.videoHeight || null, duration: isFinite(v.duration) ? Math.round(v.duration) : null });
      URL.revokeObjectURL(url);
    };
    v.onerror = () => { URL.revokeObjectURL(url); resolve({ width: null, height: null, duration: null }); };
    v.src = url;
  });
}

async function formVideo(root) {
  let file = null, previewUrl = null;
  const fileIn = h('input', { type: 'file', accept: 'video/*', class: 'vh', id: 'f-video' });
  const elegir = h('label', { for: 'f-video', class: 'btn dashed', style: 'display:flex;align-items:center;justify-content:center' }, '+ elegir o grabar un video');
  const preview = h('div', {});
  const bar = h('div', { class: 'bar-up', hidden: true }, h('div', {}));
  const titulo = h('input', { class: 'in', maxlength: 200, placeholder: 'título' });
  const desc = h('textarea', { class: 'in', rows: 3, maxlength: 4000, placeholder: 'algo sobre este video' });
  const album = await albumInput(localStorage.getItem('app:ultimo-album') || '');
  const tags = chipsInput();
  const fechaIn = h('input', { class: 'in', type: 'date' });
  const sw = avisoSwitch(AVISO_DEFECTO.video);
  const borrador = h('button', { type: 'button', class: 'btn', style: 'min-height:48px;font-weight:700' }, 'guardar como borrador');
  const go = h('button', { type: 'button', class: 'go' }, 'publicar →');

  fileIn.addEventListener('change', () => {
    file = fileIn.files[0] || null;
    fileIn.value = '';
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = file ? URL.createObjectURL(file) : null;
    preview.replaceChildren(file ? h('div', { class: 'thumb' },
      h('video', { src: previewUrl, controls: true, playsinline: true, preload: 'metadata', style: 'width:100%;border:2px solid var(--fg);display:block' }),
      h('button', { type: 'button', class: 'x', 'aria-label': 'quitar video', onclick: () => { file = null; preview.replaceChildren(); } }, '×'),
      h('div', { class: 'meta', style: 'font-size:13px' }, `${file.name} · ${(file.size / 1048576).toFixed(1)} MB`)) : '');
    if (file && !fechaIn.value && file.lastModified) fechaIn.value = new Date(file.lastModified).toISOString().slice(0, 10);
  });

  root.replaceChildren(elegir, fileIn, preview, bar,
    field('título', titulo), field('descripción', desc, { opt: '(opcional)' }),
    album.el, tags.el, field('cuándo lo grabaste', fechaIn),
    h('div', { class: 'footer' }, sw.el, borrador, go));
  leaving = () => !!file;

  const subir = (status, btn) => busy(btn, 'subiendo…', async () => {
    if (!file) return aviso('Elige un video.', 'err');
    try {
      bar.hidden = false;
      const meta = await videoMeta(file);
      const up = await uploadFile(file, p => { bar.firstChild.style.width = `${Math.round(p * 100)}%`; btn.textContent = `subiendo ${Math.round(p * 100)}%…`; });
      btn.textContent = 'guardando…';
      const r = await api('/app/api/videos', { method: 'POST', body: {
        file: { key: up.key, name: up.name, size: up.size, ...meta },
        title: titulo.value, description: desc.value, album: album.get(), tags: tags.get(),
        taken_at: fechaIn.value || null, status, notify: status === 'published' && sw.get(),
      } });
      localStorage.setItem('app:ultimo-album', album.get());
      albumesCache = null;
      file = null;
      leaving = null;
      avisoTrasNavegar(status === 'draft' ? 'Video guardado como borrador.' : `Video publicado${r.notified ? ', y se avisó a los suscriptores' : ''}.`);
      location.hash = '#inicio';
    } catch (e) { aviso(e, 'err'); }
    finally { bar.hidden = true; }
  });
  borrador.addEventListener('click', () => subir('draft', borrador));
  go.addEventListener('click', () => subir('published', go));
}

// --- textos de la página -----------------------------------------------------------
//
// Los textos fijos del sitio (perfil, fijado, me gusta, enlaces, página /ahora).
// Cada bloque se guarda por separado en /app/api/pagina/{bloque}. Mientras un
// bloque no se guarde, el sitio muestra el texto escrito en su HTML, que es el
// mismo con que se prellena el formulario (PAGINA_ORIGINAL).

const PAGINA_ORIGINAL = {
  perfil: {
    nombre: 'Javier Fuenzalida Martínez',
    alias: '@serchi · Sir. Chi · ingeniero informático',
    descripcion: 'Me encanta la creatividad y aprender a hacer cosas distintas. Aquí publico lo que escribo, las fotos que revelo y en qué ando, ==sin redes sociales de por medio.==',
  },
  fijado: {
    visible: true,
    titulo: 'Por qué no estoy en redes sociales.',
    texto: 'Hice esta página como una forma de alejarme de las redes sociales, que creo le han causado un gran daño a la sociedad moderna. Internet debería ser un espacio libre, donde uno pueda decidir lo que quiere ver y cómo se quiere presentar ante los demás.\n\nLlevo algunos meses sin redes y creo que ha sido una de las grandes decisiones de mi vida. Veremos si en algún minuto siento presión social por volver ==(no creo)==.',
  },
  me_gusta: {
    texto: 'programación, música (escuchar, mezclar y hacer), arte, fotografía, esoterismo, ciencia de datos e IA, cine, computación y todo lo creativo.',
  },
  sitios: { items: [] },
  otras_paginas: { items: [{ texto: 'el código de esta web', url: 'https://github.com/JavierFuenza/Web-Personal' }] },
  ahora: {
    bajada: 'En qué estoy en esta etapa de mi vida. Si no nos vemos hace tiempo, esto es lo que te contaría.',
    secciones: [
      { titulo: 'TRABAJO', texto: 'En el proyecto **Aguas Transparentes**, entre DUOC y la DGA.' },
      { titulo: 'LEYENDO', texto: '*Breve historia de la filosofía*, de Humberto Giannini.' },
      { titulo: 'APRENDIENDO', texto: 'Unas certificaciones de Google.\nDesarrollo de videojuegos.' },
      { titulo: 'PROYECTOS', texto: '[en curso] Esta página.\n[largo plazo] Armar un servidor en mi casa.\n[idea] Una página para mi proyecto de DJ.\n[idea] Un videojuego y dos proyectos de informática.' },
      { titulo: 'CUERPO', texto: 'Haciendo ejercicio y tratando de mantenerme dentro de la dieta (cuesta).' },
    ],
  },
};

function bloquePagina(titulo, ayuda, campos, onSave, guardado) {
  const go = h('button', { type: 'button', class: 'btn dark', style: 'width:100%' }, 'guardar');
  const estado = h('p', { class: 'hint' }, guardado ? `Guardado el ${fecha(guardado)}.` : 'Todavía con el texto original de la página.');
  go.addEventListener('click', () => busy(go, 'guardando…', async () => {
    try {
      const r = await onSave();
      estado.textContent = `Guardado el ${fecha(r?.updated_at)}.`;
      aviso('Guardado. Ya se ve en la página.');
    } catch (e) { aviso(e, 'err'); }
  }));
  return h('section', { class: 'card', style: 'display:flex;flex-direction:column;gap:12px' },
    h('h2', { class: 'sec', style: 'margin:0' }, titulo),
    ayuda ? h('p', { class: 'hint' }, ayuda) : null,
    ...campos, estado, go);
}

function campoTexto(label, value, { rows = 0, max = 1000, opt = null, onInput } = {}) {
  const el = rows
    ? h('textarea', { class: 'in', rows, maxlength: max, value: value || '' })
    : h('input', { class: 'in', maxlength: max, value: value || '' });
  el.addEventListener('input', onInput);
  return { el: field(label, el, { opt }), get: () => el.value };
}

function interruptor(label, detalle, on, onChange) {
  let state = !!on;
  const btn = h('button', { type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(state) },
    h('span', { class: 'knob', 'aria-hidden': 'true' }),
    h('span', {}, h('strong', {}, label), h('br'), h('small', {}, detalle)));
  btn.addEventListener('click', () => { state = !state; btn.setAttribute('aria-checked', String(state)); onChange(); });
  return { el: btn, get: () => state };
}

// Lista editable de filas (enlaces o secciones de /ahora).
function listaFilas(inicial, nueva, dibujar, etiquetaAgregar, onChange) {
  let filas = inicial.map(f => ({ ...f }));
  const cont = h('div', { style: 'display:flex;flex-direction:column;gap:10px' });
  const render = () => cont.replaceChildren(...filas.map((f, i) => {
    const quitar = h('button', { type: 'button', class: 'btn', style: 'width:48px;flex:none', 'aria-label': `quitar fila ${i + 1}`,
      onclick: () => { filas.splice(i, 1); onChange(); render(); } }, '×');
    const subir = i > 0 ? h('button', { type: 'button', class: 'btn', style: 'width:48px;flex:none', 'aria-label': `subir fila ${i + 1}`,
      onclick: () => { [filas[i - 1], filas[i]] = [filas[i], filas[i - 1]]; onChange(); render(); } }, '↑') : null;
    return h('div', { class: 'row', style: 'align-items:flex-start' },
      h('div', { class: 'grow', style: 'display:flex;flex-direction:column;gap:6px' }, ...dibujar(f, i, onChange)), subir, quitar);
  }));
  const add = h('button', { type: 'button', class: 'btn dashed' }, etiquetaAgregar);
  add.addEventListener('click', () => { filas.push(nueva()); onChange(); render(); cont.lastElementChild?.querySelector('input, textarea')?.focus(); });
  render();
  return { els: [cont, add], get: () => filas };
}

function inputFila(f, key, attrs, onChange, tag = 'input') {
  const el = h(tag, { class: 'in', value: f[key] || '', ...attrs });
  el.addEventListener('input', () => { f[key] = el.value; onChange(); });
  return el;
}

const dibujarEnlace = (f, i, onChange) => [
  inputFila(f, 'texto', { placeholder: 'texto del enlace', 'aria-label': `texto del enlace ${i + 1}`, maxlength: 120 }, onChange),
  inputFila(f, 'url', { placeholder: 'https://…', 'aria-label': `dirección del enlace ${i + 1}`, type: 'url', inputmode: 'url', autocapitalize: 'none', maxlength: 500 }, onChange),
];

const dibujarSeccion = (f, i, onChange) => [
  inputFila(f, 'titulo', { placeholder: 'TÍTULO (ej. LEYENDO)', 'aria-label': `título de la sección ${i + 1}`, maxlength: 60 }, onChange),
  inputFila(f, 'texto', { rows: 3, placeholder: 'una línea = párrafo; varias líneas = lista', 'aria-label': `texto de la sección ${i + 1}`, maxlength: 2000 }, onChange, 'textarea'),
];

async function viewPagina() {
  setTab('pagina');
  setTop({ title: 'Página', right: h('a', { href: SITE, target: '_blank', rel: 'noopener' }, 'ver ↗') });
  $view.replaceChildren(h('p', { class: 'hint' }, 'Cargando…'));
  let datos = {};
  try { datos = await api('/app/api/pagina'); } catch (e) { aviso(e, 'err'); }
  const val = k => datos[k] || PAGINA_ORIGINAL[k];
  const sucios = new Set();
  const marcar = k => () => sucios.add(k);
  const guardar = (k, valor) => async () => {
    const r = await api(`/app/api/pagina/${k}`, { method: 'PUT', body: valor() });
    datos[k] = r;
    sucios.delete(k);
    return r;
  };

  const perfil = val('perfil');
  const nombre = campoTexto('nombre', perfil.nombre, { max: 120, onInput: marcar('perfil') });
  const alias = campoTexto('debajo del nombre', perfil.alias, { max: 160, onInput: marcar('perfil') });
  const desc = campoTexto('descripción', perfil.descripcion, { rows: 4, onInput: marcar('perfil') });

  const fij = val('fijado');
  const fijVisible = interruptor('mostrar el fijado', 'El texto que sale arriba de la bitácora en la portada.', fij.visible, marcar('fijado'));
  const fijTitulo = campoTexto('título', fij.titulo, { max: 200, onInput: marcar('fijado') });
  const fijTexto = campoTexto('texto', fij.texto, { rows: 7, max: 4000, opt: '(línea en blanco = párrafo nuevo)', onInput: marcar('fijado') });

  const ah = val('ahora');
  const bajada = campoTexto('bajada', ah.bajada, { rows: 2, max: 500, onInput: marcar('ahora') });
  const secciones = listaFilas(ah.secciones || [], () => ({ titulo: '', texto: '' }), dibujarSeccion, '+ añadir sección', marcar('ahora'));

  const gusta = campoTexto('me gusta', val('me_gusta').texto, { rows: 3, onInput: marcar('me_gusta') });
  const sitios = listaFilas(val('sitios').items || [], () => ({ texto: '', url: '' }), dibujarEnlace, '+ añadir sitio', marcar('sitios'));
  const otras = listaFilas(val('otras_paginas').items || [], () => ({ texto: '', url: '' }), dibujarEnlace, '+ añadir página', marcar('otras_paginas'));

  leaving = () => sucios.size > 0;
  const fechaDe = k => datos[k]?.updated_at;

  $view.replaceChildren(
    h('p', { class: 'hint' }, 'Los textos fijos de javierfuenzam.com.'),
    bloquePagina('PERFIL', 'La cabecera de la portada.', [nombre.el, alias.el, desc.el],
      guardar('perfil', () => ({ nombre: nombre.get(), alias: alias.get(), descripcion: desc.get() })), fechaDe('perfil')),
    bloquePagina('FIJADO', null, [fijVisible.el, fijTitulo.el, fijTexto.el],
      guardar('fijado', () => ({ visible: fijVisible.get(), titulo: fijTitulo.get(), texto: fijTexto.get() })), fechaDe('fijado')),
    bloquePagina('PÁGINA /AHORA', 'Lo que estás haciendo. Sale completo en /ahora, y la portada muestra la primera línea de cada sección. Para un sello en proyectos, empieza la línea con [en curso], [largo plazo] o [idea].',
      [bajada.el, ...secciones.els],
      guardar('ahora', () => ({ bajada: bajada.get(), secciones: secciones.get() })), fechaDe('ahora')),
    bloquePagina('ME GUSTA', 'La columna lateral de la portada.', [gusta.el],
      guardar('me_gusta', () => ({ texto: gusta.get() })), fechaDe('me_gusta')),
    bloquePagina('SITIOS QUE SIGO', 'Sitios personales que recomiendas. Si no hay ninguno, la sección no aparece.', sitios.els,
      guardar('sitios', () => ({ items: sitios.get() })), fechaDe('sitios')),
    bloquePagina('MIS OTRAS PÁGINAS', null, otras.els,
      guardar('otras_paginas', () => ({ items: otras.get() })), fechaDe('otras_paginas')));
}

// --- libro de visitas ----------------------------------------------------------

async function refreshBadge() {
  try {
    const r = await api('/app/api/guestbook?status=pending&limit=1');
    const n = r.total || 0;
    $badge.textContent = String(n);
    $badge.hidden = n === 0;
    return n;
  } catch {
    $badge.hidden = true;
    return 0;
  }
}

async function viewVisitas(estado = 'pending') {
  setTab('visitas');
  setTop({ title: 'Libro de visitas' });
  const tabs = h('div', { class: 'seg two-tabs', role: 'tablist', 'aria-label': 'Firmas' },
    h('button', { type: 'button', role: 'tab', 'aria-selected': String(estado === 'pending'), onclick: () => { location.hash = '#visitas'; } }, 'por leer'),
    h('button', { type: 'button', role: 'tab', 'aria-selected': String(estado === 'approved'), onclick: () => { location.hash = '#visitas/publicadas'; } }, 'publicadas'));
  const lista = h('div', { style: 'display:flex;flex-direction:column;gap:12px' });
  $view.replaceChildren(tabs,
    h('p', { class: 'hint' }, 'Nada sale en la página hasta que lo apruebes. Si respondes, la respuesta aparece debajo de la firma.'),
    lista);

  let r;
  try {
    r = await api(`/app/api/guestbook?status=${estado}&limit=50`);
  } catch (e) {
    if (e.status === 404) lista.replaceChildren(h('p', { class: 'empty' }, 'El libro de visitas todavía no está instalado en el CMS.'));
    else aviso(e, 'err');
    return;
  }
  if (estado === 'pending') tabs.firstChild.textContent = `por leer (${r.total})`;
  if (!r.items.length) {
    lista.replaceChildren(h('p', { class: 'empty' }, estado === 'pending' ? 'No hay firmas por leer.' : 'Todavía no hay firmas publicadas.'));
    return;
  }
  lista.replaceChildren(...r.items.map(g => firma(g, estado)));
}

function firma(g, estado) {
  const card = h('article', { class: 'card' });
  const quitar = () => { card.remove(); refreshBadge(); };
  const patch = async (body, btn, label) => busy(btn, label, async () => {
    try {
      const upd = await api(`/app/api/guestbook/${g.id}`, { method: 'PATCH', body });
      Object.assign(g, upd || body);
      if (body.status === 'approved' && estado === 'pending') quitar();
      else draw();
    } catch (e) { aviso(e, 'err'); }
  });
  const borrar = async btn => {
    if (!confirm(`¿Borrar la firma de ${g.name}? No se puede deshacer.`)) return;
    await busy(btn, 'borrando…', async () => {
      try { await api(`/app/api/guestbook/${g.id}`, { method: 'DELETE' }); quitar(); }
      catch (e) { aviso(e, 'err'); }
    });
  };

  const draw = (respondiendo = false) => {
    const who = h('div', { class: 'who' }, h('strong', {}, g.name || 'anónimo'));
    if (g.website) {
      const href = /^https?:\/\//i.test(g.website) ? g.website : `https://${g.website}`;
      who.append(' · ', h('a', { href, target: '_blank', rel: 'noopener nofollow ugc' }, g.website.replace(/^https?:\/\//i, '')));
    }
    who.append(` · ${fecha(g.created_at)}`);
    const parts = [];
    if (g.flag) parts.push(h('div', { class: 'flag' }, g.flag));
    parts.push(who, h('p', { class: 'msg' }, g.message));
    if (g.reply && !respondiendo) parts.push(h('p', { class: 'reply' }, h('strong', {}, 'tu respuesta: '), g.reply));

    if (respondiendo) {
      const ta = h('textarea', { class: 'in', rows: 3, value: g.reply || '' });
      const ok = h('button', { type: 'button', class: 'btn dark' }, estado === 'pending' ? 'aprobar y responder' : 'guardar respuesta');
      ok.addEventListener('click', () => patch(
        estado === 'pending' ? { status: 'approved', reply: ta.value.trim() || null } : { reply: ta.value.trim() || null },
        ok, 'guardando…'));
      parts.push(h('div', { style: 'margin-top:12px' }, field('tu respuesta', ta, { opt: '(sale debajo del mensaje)' })),
        h('div', { class: 'actions' }, ok, h('button', { type: 'button', class: 'btn', style: 'flex:none', onclick: () => draw() }, 'cancelar')));
      card.replaceChildren(...parts);
      ta.focus();
      return;
    }
    const acciones = h('div', { class: 'actions' });
    if (estado === 'pending') {
      const ap = h('button', { type: 'button', class: 'btn dark' }, 'aprobar');
      ap.addEventListener('click', () => patch({ status: 'approved' }, ap, 'aprobando…'));
      acciones.append(ap);
    } else {
      const oc = h('button', { type: 'button', class: 'btn' }, 'ocultar');
      oc.addEventListener('click', () => patch({ status: 'pending' }, oc, 'ocultando…').then(() => card.remove()));
      acciones.append(oc);
    }
    acciones.append(h('button', { type: 'button', class: 'btn', onclick: () => draw(true) }, g.reply ? 'editar respuesta' : 'responder'));
    const del = h('button', { type: 'button', class: 'btn danger' }, 'borrar');
    del.addEventListener('click', () => borrar(del));
    acciones.append(del);
    parts.push(acciones);
    card.replaceChildren(...parts);
  };
  draw();
  return card;
}

// --- ajustes --------------------------------------------------------------------

function viewAjustes() {
  setTab('ajustes');
  setTop({ title: 'Ajustes' });
  $view.replaceChildren(
    h('p', { class: 'hint' }, 'Conectado como ', h('strong', {}, me?.email || '—'), '.'),
    h('a', { class: 'btn', href: SITE, target: '_blank', rel: 'noopener', style: 'text-decoration:none;display:flex;align-items:center' }, 'ver la página ↗'),
    h('a', { class: 'btn', href: '/cdn-cgi/access/logout', style: 'text-decoration:none;display:flex;align-items:center' }, 'cerrar sesión'),
    h('p', { class: 'hint' }, 'Para instalar la app: en Android, menú ⋮ › «Instalar app»; en iPhone, desde Safari, Compartir › «Agregar a pantalla de inicio».'),
    h('p', { class: 'hint' }, 'El botón «md» de arriba muestra el formato que aceptan los textos.'),
    h('h2', { class: 'sec' }, 'MODO'),
    (() => {
      const actual = temaGuardado();
      const seg = h('div', { class: 'seg', style: 'grid-template-columns:repeat(3,1fr)', role: 'group', 'aria-label': 'modo claro u oscuro' });
      const opciones = [['auto', 'automático'], ['claro', 'claro'], ['oscuro', 'oscuro']];
      const pintar = sel => seg.replaceChildren(...opciones.map(([k, label]) => h('button', {
        type: 'button', 'aria-pressed': String(k === sel),
        onclick: () => { aplicarTema(k); pintar(k); },
      }, label)));
      pintar(actual);
      return seg;
    })(),
    h('p', { class: 'hint' }, 'Automático sigue el modo del teléfono.'));
}

// --- modo claro / oscuro --------------------------------------------------------
// 'auto' sigue al sistema; 'claro' u 'oscuro' lo fijan (localStorage 'app:tema').
// El <script> del <head> lo aplica antes de pintar; aquí se cambia desde Ajustes.

function temaGuardado() {
  try { return localStorage.getItem('app:tema') || 'auto'; } catch { return 'auto'; }
}

function aplicarTema(tema) {
  try {
    if (tema === 'auto') localStorage.removeItem('app:tema');
    else localStorage.setItem('app:tema', tema);
  } catch {}
  if (tema === 'auto') delete document.documentElement.dataset.tema;
  else document.documentElement.dataset.tema = tema;
  colorBarra();
}

// Color de la barra del sistema (theme-color) igual al fondo que se ve.
function colorBarra() {
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim() || '#FFFFFF';
}
if (window.matchMedia) window.matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', colorBarra);
colorBarra();

// --- router ------------------------------------------------------------------------

async function route() {
  aviso(flash);
  flash = null;
  leaving = null;
  window.scrollTo(0, 0);
  const [name, a, b] = (location.hash.slice(1) || 'inicio').split('/');
  $view.classList.remove('selecting');
  try {
    if (name === 'editar' && a) await viewEditar(Number(a));
    else if (name === 'publicar') await viewPublicar(a || 'fotos', b ? Number(b) : null);
    else if (name === 'visitas') await viewVisitas(a === 'publicadas' ? 'approved' : 'pending');
    else if (name === 'pagina') await viewPagina();
    else if (name === 'ajustes') viewAjustes();
    else await viewInicio();
  } catch (e) {
    aviso(e, 'err');
  }
}

let lastHash = location.hash;
window.addEventListener('hashchange', () => {
  if (leaving && leaving() && !confirm('Tienes cambios sin publicar. ¿Salir igual?')) {
    history.replaceState(null, '', lastHash || '#inicio');
    return;
  }
  lastHash = location.hash;
  route();
});
window.addEventListener('beforeunload', e => { if (leaving && leaving()) e.preventDefault(); });

(async () => {
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/app/sw.js', { scope: '/app/' }).catch(() => {});
  try {
    me = await api('/app/api/me');
  } catch (e) {
    aviso(e, 'err');
  }
  refreshBadge();
  route();
})();

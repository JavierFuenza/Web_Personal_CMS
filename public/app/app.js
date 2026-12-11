// App para publicar desde el movil (PWA). Sin framework: rutas por hash,
// vistas construidas con el helper `h` (nunca innerHTML con datos).
//
// Habla con el mismo Worker del panel, detras de Cloudflare Access:
//   /app/api/*            endpoints de la app (src/app_api.py)
//   /app/api/guestbook    moderacion del libro de visitas (src/guestbook_admin.py)
//   /app/api/newsletter   estadisticas y avisos (src/newsletter.py)
//   /upload-url           URL firmada para subir directo a R2 (la usa el panel)

const SITE = 'https://javierfuenzam.com';
const BLOG = 'https://blog.javierfuenzam.com';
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

function putWithProgress(url, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    if (file.type) xhr.setRequestHeader('Content-Type', file.type);
    xhr.upload.onprogress = e => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onload = () => (xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(`R2 respondió ${xhr.status}`)));
    xhr.onerror = () => reject(new Error('Falló la subida a R2'));
    xhr.send(file);
  });
}

async function uploadFile(file, onProgress = () => {}) {
  const { key, url } = await api('/upload-url', { method: 'POST', body: { filename: file.name || 'foto.jpg', content_type: file.type } });
  await putWithProgress(url, file, onProgress);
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
  return `/editar/${it.id}`; // fotos y videos: el formulario completo del panel
}

function feedRow(it, sub) {
  const n = it.group ? it.group.length : 1;
  const tipo = it.kind === 'photo' && n > 1 ? '▣ fotos' : (TIPO[it.kind] || it.kind);
  let titulo = it.title || (it.kind === 'photo' ? 'foto sin título' : 'sin título');
  if (it.kind === 'photo' && n > 1) titulo = `${n} fotos${it.album_name ? ` en ${it.album_name}` : ''}`;
  if (it.kind === 'note' && titulo.length > 80) titulo = titulo.slice(0, 80) + '…';
  return h('li', {},
    h('div', { style: 'min-width:0' },
      h('div', { class: 'meta' }, `${fecha(it.date)} · ${tipo}`),
      h('div', { class: 't' }, titulo),
      sub ? h('div', { class: 'meta' }, sub) : null),
    h('a', { class: 'btn', href: editHref(it) }, 'editar'));
}

async function viewInicio() {
  setTab('inicio');
  setTop({ right: h('a', { href: SITE, target: '_blank', rel: 'noopener' }, 'ver la página ↗') });
  const banner = h('a', { class: 'banner', href: '#visitas', hidden: true });
  const stats = h('div', { class: 'stats', hidden: true });
  const drafts = h('ul', { class: 'list' });
  const pub = h('ul', { class: 'list' });
  const more = h('button', { class: 'more', type: 'button', hidden: true }, 'ver todo lo publicado');
  $view.replaceChildren(
    h('a', { class: 'big', href: '#publicar' }, '+ publicar algo'),
    banner, stats,
    h('h2', { class: 'sec' }, 'BORRADORES'), drafts,
    h('h2', { class: 'sec' }, 'PUBLICADO'), pub, more);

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
      ? groupFeed(d.items).map(it => feedRow(it, 'sin publicar'))
      : [h('li', {}, h('p', { class: 'empty' }, 'No hay borradores.'))]));
  } catch (e) { aviso(e, 'err'); }

  let offset = 0;
  const LIMIT = 30;
  const loadPub = async () => {
    const p = await api(`/app/api/feed?status=published&limit=${LIMIT}&offset=${offset}`);
    offset += p.items.length;
    if (offset === p.items.length && !p.items.length) pub.replaceChildren(h('li', {}, h('p', { class: 'empty' }, 'Todavía no hay nada publicado.')));
    else pub.append(...groupFeed(p.items).map(it => feedRow(it)));
    more.hidden = p.items.length < LIMIT;
  };
  more.addEventListener('click', () => busy(more, 'cargando…', loadPub).catch(e => aviso(e, 'err')));
  try { await loadPub(); } catch (e) { aviso(e, 'err'); }
}

// --- publicar --------------------------------------------------------------------

const TIPOS = [['fotos', '▣ fotos'], ['nota', '— nota'], ['escrito', '§ escrito'], ['ahora', '◷ ahora']];
const AVISO_DEFECTO = { fotos: true, nota: false, escrito: true };

async function viewPublicar(tipo = 'fotos', id = null) {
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
  const forms = { fotos: formFotos, nota: formNota, escrito: formEscrito, ahora: formAhora };
  await (forms[tipo] || formFotos)(body, id);
}

async function formFotos(root) {
  let items = []; // {file, url, title}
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
  const sw = avisoSwitch(AVISO_DEFECTO.fotos);
  const go = h('button', { type: 'button', class: 'go' }, 'publicar →');

  const render = () => {
    count.textContent = `fotos (${items.length})`;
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
      items.push({ file, url: URL.createObjectURL(file), title: '' });
      if (!fechaIn.value) { const d = await exifDate(file); if (d) fechaIn.value = d; }
    }
    render();
  };
  camera.addEventListener('change', () => { addFiles([...camera.files]); camera.value = ''; });
  gallery.addEventListener('change', () => { addFiles([...gallery.files]); gallery.value = ''; });
  album.addEventListener('change', () => { albumNuevo.hidden = album.value !== '__nuevo'; if (!albumNuevo.hidden) albumNuevo.focus(); });

  root.replaceChildren(
    h('div', { style: 'display:flex;flex-direction:column;gap:6px' }, count, grid),
    h('div', { class: 'field' }, h('label', { for: 'f-album' }, 'álbum'), album, albumNuevo),
    field('texto', texto, { opt: '(opcional)' }),
    tags.el,
    h('div', { class: 'two' }, field('cámara', camara), field('película', pelicula)),
    field('cuándo la tomaste', fechaIn),
    h('div', { class: 'footer' }, sw.el, go));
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

  go.addEventListener('click', async () => {
    if (!items.length) return aviso('Agrega al menos una foto.', 'err');
    const albumName = album.value === '__nuevo' ? albumNuevo.value.trim() : album.value;
    if (album.value === '__nuevo' && !albumName) return aviso('Ponle nombre al álbum nuevo.', 'err');
    go.disabled = true;
    try {
      const files = [];
      for (let i = 0; i < items.length; i++) {
        const it = items[i];
        go.textContent = `subiendo ${i + 1}/${items.length}…`;
        const up = it.uploaded || await uploadFile(it.file, p => { it.bar.style.width = `${Math.round(p * 100)}%`; });
        it.uploaded = up; // si algo falla despues, no se vuelve a subir
        files.push({ ...up, title: it.title.trim() || null });
      }
      go.textContent = 'guardando…';
      const r = await api('/app/api/photos', { method: 'POST', body: {
        files, album: albumName || null, text: texto.value, tags: tags.get(),
        camera_model: camara.value, film_stock: pelicula.value, taken_at: fechaIn.value || null,
        notify: sw.get(),
      } });
      localStorage.setItem('app:ultimo-album', albumName || '');
      localStorage.setItem('app:ultima-camara', camara.value);
      localStorage.setItem('app:ultima-pelicula', pelicula.value);
      items.forEach(it => URL.revokeObjectURL(it.url));
      items = [];
      leaving = null;
      avisoTrasNavegar(`Publicadas ${r.ids.length} ${r.ids.length === 1 ? 'foto' : 'fotos'}${r.notified ? ', y se avisó a los suscriptores' : ''}.`);
      location.hash = '#inicio';
    } catch (e) {
      aviso(e, 'err');
    } finally {
      go.disabled = false;
      go.textContent = 'publicar →';
    }
  });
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
  else if (kind === 'i') { ins = `_${sel || 'cursiva'}_`; caret = sel ? null : [s + 1, s + 8]; }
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
  const fotoIn = h('input', { type: 'file', accept: 'image/*', class: 'vh', id: 'f-esc-foto' });
  const sw = avisoSwitch(AVISO_DEFECTO.escrito);
  const borrador = h('button', { type: 'button', class: 'btn', style: 'min-height:48px;font-weight:700' }, 'guardar como borrador');
  const go = h('button', { type: 'button', class: 'go' }, 'publicar →');
  let publicado = false;
  let dirty = false;

  const tool = (label, aria, kind, style = '') => h('button', { type: 'button', 'aria-label': aria, style, onclick: () => mdTool(ta, kind) }, label);
  const toolbar = h('div', { class: 'toolbar', role: 'toolbar', 'aria-label': 'Formato' },
    tool('B', 'negrita', 'b', 'font-weight:700'), tool('I', 'cursiva', 'i', 'font-style:italic'),
    tool('§', 'subtítulo', 'h'), tool('↗', 'enlace', 'a'),
    h('label', { for: 'f-esc-foto', 'aria-label': 'insertar foto', style: 'flex:1;display:flex;align-items:center;justify-content:center;border-left:2px solid #000;cursor:pointer;min-height:44px' }, '▣'));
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
    borrador,
    h('div', { class: 'footer' }, sw.el, go));

  if (id) {
    try {
      const p = await api(`/app/api/posts/${id}`);
      titulo.value = p.title || '';
      ta.value = p.body || '';
      tagsIn.value = (p.tags || []).join(', ');
      publicado = p.status === 'published';
      if (publicado) {
        sw.el.hidden = true;
        borrador.textContent = 'pasar a borrador';
        go.textContent = 'guardar →';
        root.prepend(h('p', { class: 'hint' }, 'Publicado el ', fecha(p.published_at), ' en ', h('a', { href: `${BLOG}/${encodeURIComponent(p.slug)}`, target: '_blank', rel: 'noopener' }, 'el blog ↗'), '.'));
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

async function formAhora(root) {
  const list = h('div', { style: 'display:flex;flex-direction:column;gap:10px' });
  const add = h('button', { type: 'button', class: 'btn dashed' }, '+ añadir línea');
  const go = h('button', { type: 'button', class: 'go' }, 'actualizar /ahora →');
  const info = h('p', { class: 'hint' }, 'Lo que estás haciendo estos días. Sale en la portada y en /ahora; la fecha se actualiza sola.');
  let lines = [];
  const render = () => list.replaceChildren(...lines.map((l, i) => {
    const input = h('input', { class: 'in grow', value: l, 'aria-label': `línea ${i + 1}`, maxlength: 200 });
    input.addEventListener('input', () => { lines[i] = input.value; });
    return h('div', { class: 'row' }, input,
      h('button', { type: 'button', class: 'btn', style: 'width:48px;flex:none', 'aria-label': `quitar línea ${i + 1}`, onclick: () => { lines.splice(i, 1); render(); } }, '×'));
  }));
  add.addEventListener('click', () => { lines.push(''); render(); list.lastElementChild?.querySelector('input')?.focus(); });
  root.replaceChildren(info, list, add, h('div', { class: 'footer' }, go));
  try {
    const a = await api('/app/api/ahora');
    lines = a.lines.length ? a.lines : [''];
    if (a.updated_at) info.append(` Última vez: ${fecha(a.updated_at)}.`);
  } catch (e) { lines = ['']; aviso(e, 'err'); }
  render();
  go.addEventListener('click', () => busy(go, 'guardando…', async () => {
    try {
      await api('/app/api/ahora', { method: 'PUT', body: { lines: lines.map(l => l.trim()).filter(Boolean) } });
      avisoTrasNavegar('/ahora actualizado.');
      location.hash = '#inicio';
    } catch (e) { aviso(e, 'err'); }
  }));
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
    h('a', { class: 'btn', href: '/panel', style: 'text-decoration:none;display:flex;align-items:center' }, 'abrir el panel completo'),
    h('a', { class: 'btn', href: SITE, target: '_blank', rel: 'noopener', style: 'text-decoration:none;display:flex;align-items:center' }, 'ver la página ↗'),
    h('a', { class: 'btn', href: '/cdn-cgi/access/logout', style: 'text-decoration:none;display:flex;align-items:center' }, 'cerrar sesión'),
    h('p', { class: 'hint' }, 'Fotos y videos se editan en el panel completo. Para instalar la app: menú del navegador › «Agregar a pantalla de inicio».'));
}

// --- router ------------------------------------------------------------------------

async function route() {
  aviso(flash);
  flash = null;
  leaving = null;
  window.scrollTo(0, 0);
  const [name, a, b] = (location.hash.slice(1) || 'inicio').split('/');
  try {
    if (name === 'publicar') await viewPublicar(a || 'fotos', b ? Number(b) : null);
    else if (name === 'visitas') await viewVisitas(a === 'publicadas' ? 'approved' : 'pending');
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

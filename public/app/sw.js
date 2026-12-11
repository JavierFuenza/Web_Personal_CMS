// Service worker de la app. Guarda el "cascaron" (HTML, CSS, JS, iconos) para
// que abra al instante y sin red; los datos (/app/api, /upload-url) siempre van
// a la red, nunca se cachean. Sube CACHE al cambiar cualquier archivo del cascaron.
const CACHE = 'publicar-v1';
const SHELL = [
  '/app/',
  '/app/app.css',
  '/app/app.js',
  '/app/manifest.webmanifest',
  '/app/icons/icon-192.png',
];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE)
    .then(c => c.addAll(SHELL.map(u => new Request(u, { credentials: 'same-origin' }))))
    .catch(() => {})  // sin sesion de Access todavia: se llena en la proxima visita
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (!url.pathname.startsWith('/app/') || url.pathname.startsWith('/app/api/')) return;

  // Red primero (asi Access puede pedir login y los cambios llegan enseguida);
  // si no hay red, lo guardado.
  e.respondWith(
    fetch(e.request).then(res => {
      if (res.ok && res.type === 'basic') {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(e.request.mode === 'navigate' ? '/app/' : e.request, copy));
      }
      return res;
    }).catch(() => caches.match(e.request.mode === 'navigate' ? '/app/' : e.request))
  );
});

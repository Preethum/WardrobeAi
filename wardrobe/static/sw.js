// Wardrobe service worker: app shell cached for fast/offline start; API and photos always go to the network
// (photos fall back to cache if offline). Bump VERSION to invalidate.
const VERSION = 'v7';
const SHELL = ['/', '/manifest.webmanifest', '/icon.svg', '/icon-192.png', '/icon-512.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSION && k !== 'photos').map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api') || url.pathname.startsWith('/mcp')) return;
  if (url.pathname.startsWith('/photos/')) {            // cache-as-you-browse, offline fallback
    e.respondWith(fetch(req).then(r => { const copy = r.clone(); caches.open('photos').then(c => c.put(req, copy)); return r; })
      .catch(() => caches.match(req)));
    return;
  }
  e.respondWith(fetch(req).then(r => { const copy = r.clone(); caches.open(VERSION).then(c => c.put(req, copy)); return r; })  // network-first
    .catch(() => caches.match(req).then(m => m || caches.match('/'))));
});

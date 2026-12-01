const CACHE = 'medqa-rag-v1';
const ASSETS = ['/', '/manifest.json', '/icon.png'];
self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS))));
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  if (e.request.url.includes('/ask') || e.request.url.includes('/admin/')) return;
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});

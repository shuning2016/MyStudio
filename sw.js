// MyAIS Studio Service Worker
// 页面：网络优先、离线回退缓存；图标/示例图：缓存优先；接口、视频、生成结果：永远走网络、不缓存。
const VERSION = 'v26-2026-12-19-anime';
const CACHE = 'mystudio-' + VERSION;
const SHELL = ['/simple.html', '/studio.html', '/anime.html', '/library.html', '/lib.js', '/lib.css', '/manifest.webmanifest',
  '/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-512.png', '/icons/apple-touch-icon.png',
  '/samples/sample1.svg', '/samples/sample2.svg', '/samples/sample3.svg'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith('mystudio-') && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/api/') || /\.(mp4|mov|webm)$/i.test(url.pathname) || url.pathname.startsWith('/outputs/') || url.pathname.startsWith('/media/')) return;
  const isPage = req.mode === 'navigate' || url.pathname.endsWith('.html');
  if (isPage) {
    e.respondWith(fetch(req).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(url.pathname === '/' ? '/simple.html' : url.pathname, copy)); }
      return res;
    }).catch(() => caches.match(url.pathname === '/' ? '/simple.html' : url.pathname).then((r) => r || caches.match('/simple.html'))));
    return;
  }
  e.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
    return res;
  })));
});

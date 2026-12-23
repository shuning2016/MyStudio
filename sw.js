// MyAIS Studio Service Worker
// 页面和它用的脚本、样式：都是网络优先、离线回退缓存（必须同一套规则：以前脚本缓存优先，新页面配上旧 lib.js，
// 手机传照片报 MyLib.exifDate is not a function，2026-12-23）；图标/示例图：缓存优先；接口、视频、生成结果：永远走网络、不缓存。
const VERSION = 'v27-2026-12-23-fresh-js';
const CACHE = 'mystudio-' + VERSION;
const SHELL = ['/simple.html', '/studio.html', '/anime.html', '/library.html', '/lib.js', '/pwa.js', '/lib.css', '/manifest.webmanifest',
  '/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-512.png', '/icons/apple-touch-icon.png',
  '/samples/sample1.svg', '/samples/sample2.svg', '/samples/sample3.svg'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL.map((u) => new Request(u, {cache: 'reload'})))).then(() => self.skipWaiting()));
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
  if (/\.(js|css|webmanifest)$/i.test(url.pathname)) {
    e.respondWith(fetch(req, {cache: 'no-cache'}).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return res;
    }).catch(() => caches.match(req).then((r) => r || Response.error())));
    return;
  }
  e.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
    return res;
  })));
});

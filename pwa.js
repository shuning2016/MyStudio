// 注册 Service Worker；新版本接管后自动刷新一次
if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
  const hadController = !!navigator.serviceWorker.controller;
  navigator.serviceWorker.register('/sw.js').catch(() => {});
  let reloaded = false;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (hadController && !reloaded) { reloaded = true; location.reload(); }
  });
}

// 登录：用 fuofuo.com 的账号（cookie 在 .fuofuo.com 上共享）。没登录就去 fuofuo.com 登录页，登录完回到这一页。
// 本机页面（127.0.0.1）只有 Mac 主人自己用，不需要登录。
window.FUOFUO_LOGIN = (url) => {
  location.href = (url || 'https://fuofuo.com/login') + '?callbackUrl=' + encodeURIComponent(location.href);
};
if (location.protocol === 'https:' && !['127.0.0.1', 'localhost'].includes(location.hostname)) {
  fetch('/api/tools', {cache: 'no-store', credentials: 'same-origin'}).then((r) => r.json()).then((d) => {
    if (d.mode === 'login' && !d.denied) window.FUOFUO_LOGIN(d.login);
  }).catch(() => {});
}

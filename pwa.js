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
// 没登录时一定先盖上「请先登录」卡片再跳转：没跳成、按返回键回来、或被防循环拦下，看到的都是卡片，不会是一张空白的新视频页。
(() => {
  const LOGIN = 'https://fuofuo.com/login';
  const online = location.protocol === 'https:' && !['127.0.0.1', 'localhost'].includes(location.hostname);
  let going = false;   // 这次打开已经在去登录页的路上（pwa.js 和页面自己都会查登录，只跳一次）
  const card = () => document.getElementById('loginGate');
  const go = (url) => { going = true; location.href = (url || LOGIN) + '?callbackUrl=' + encodeURIComponent(location.href); };
  const check = () => fetch('/api/tools', {cache: 'no-store', credentials: 'same-origin'}).then((r) => r.json());

  function showCard(url) {
    if (card()) return;
    const d = document.createElement('div');
    d.id = 'loginGate'; d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true'); d.setAttribute('aria-labelledby', 'loginGateH');
    d.style.cssText = 'position:fixed;inset:0;z-index:9999;background:#EAF4EE;display:grid;place-items:center;padding:20px';
    d.innerHTML = `<div style="width:100%;max-width:360px;box-sizing:border-box;background:#FDFCF8;border:2px solid #DCE8DE;border-top:6px solid #E14B2A;border-radius:20px;box-shadow:0 2px 10px rgba(42,54,70,.06);padding:26px 22px;text-align:center;color:#2A3646;font-family:'Nunito','Noto Sans SC',sans-serif">
      <h2 id="loginGateH" style="margin:0 0 8px;font:600 22px/1.3 'Fredoka','Nunito','Noto Sans SC',sans-serif">请先登录</h2>
      <p style="margin:0 0 20px;font-size:15px;line-height:1.6;color:#55647A">用 fuofuo 账号登录后，你的视频和素材就会出现。</p>
      <button type="button" style="width:100%;min-height:48px;border:0;border-radius:999px;background:#E14B2A;color:#fff;box-shadow:0 4px 0 #B23319;font:600 17px 'Fredoka','Nunito','Noto Sans SC',sans-serif;cursor:pointer">去 fuofuo 登录</button></div>`;
    document.body.appendChild(d);
    const b = d.querySelector('button'); b.onclick = () => go(url); b.focus({preventScroll: true});
  }

  // fuofuo 会把已登录的人直接送回来。万一两边看法不一致会来回跳：20 秒内自动跳满 2 次就停在卡片上，由人点按钮。
  window.FUOFUO_LOGIN = (url) => {
    showCard(url);
    if (going) return;
    let seen = [];
    try { seen = JSON.parse(sessionStorage.getItem('mv.loginTrips') || '[]').filter((t) => Date.now() - t < 20000); } catch (e) {}
    if (seen.length >= 2) return;
    try { sessionStorage.setItem('mv.loginTrips', JSON.stringify(seen.concat(Date.now()))); } catch (e) {}
    go(url);
  };

  if (!online) return;
  check().then((d) => {
    if (d.mode === 'login' && !d.denied) window.FUOFUO_LOGIN(d.login);
    // 续期：fuofuo 每次被问到登录状态都会把 cookie 重新延长 30 天，所以常用 MyStudio 的人不用再登录
    else if (d.user) fetch('https://fuofuo.com/api/auth/session', {mode: 'no-cors', credentials: 'include', cache: 'no-store'}).catch(() => {});
  }).catch(() => {});

  // 按返回键回到这一页，或在别处登录后切回来：卡片还在就再查一次，登录好了就刷新
  const recheck = () => { if (!card()) return; going = false; check().then((d) => { if (d.user) location.reload(); }).catch(() => {}); };
  addEventListener('pageshow', (e) => { if (e.persisted) recheck(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) recheck(); });
})();

// 安装到桌面：Chrome 自己弹不弹安装提示由它决定（点过一次「×」会好几个月不再弹，已装过也不弹），
// 所以只要 Chrome 说「这台手机能装」，就在页面底部放一个自己的安装按钮。已经从桌面图标打开、或点了「以后再说」（14 天）就不显示。
(() => {
  const KEY = 'mv.installLater';
  const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone;
  let later = 0; try { later = +localStorage.getItem(KEY) || 0; } catch (e) {}
  let ask = null;
  const bar = () => document.getElementById('installBar');
  const hide = () => bar()?.remove();
  addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault(); ask = e;
    if (standalone() || Date.now() - later < 14 * 86400e3 || bar()) return;
    const d = document.createElement('div');
    d.id = 'installBar'; d.setAttribute('role', 'region'); d.setAttribute('aria-label', '安装到桌面');
    d.style.cssText = 'position:fixed;left:12px;right:12px;bottom:calc(12px + env(safe-area-inset-bottom));z-index:9000;max-width:480px;margin:0 auto;box-sizing:border-box;display:flex;align-items:center;gap:10px;background:#FDFCF8;border:2px solid #DCE8DE;border-top:4px solid #E14B2A;border-radius:20px;box-shadow:0 2px 10px rgba(42,54,70,.12);padding:10px 12px;color:#2A3646;font-family:"Nunito","Noto Sans SC",sans-serif';
    d.innerHTML = `<img src="/icons/icon-192.png" alt="" width="36" height="36" style="border-radius:10px;flex:none">
      <div style="flex:1;min-width:0;font-size:14px;line-height:1.35"><b style="font-family:'Fredoka','Nunito','Noto Sans SC',sans-serif;font-weight:600">装到桌面</b><br><span style="color:#55647A">以后点图标直接打开</span></div>
      <button type="button" data-i style="flex:none;min-height:40px;padding:0 16px;border:0;border-radius:999px;background:#E14B2A;color:#fff;box-shadow:0 3px 0 #B23319;font:600 15px 'Fredoka','Nunito','Noto Sans SC',sans-serif;cursor:pointer">安装</button>
      <button type="button" data-x aria-label="以后再说" style="flex:none;width:32px;height:32px;border:0;border-radius:999px;background:transparent;color:#6E7E93;font-size:20px;cursor:pointer">×</button>`;
    document.body.appendChild(d);
    d.querySelector('[data-i]').onclick = async () => {
      if (!ask) return hide();
      ask.prompt(); const r = await ask.userChoice.catch(() => ({})); ask = null; hide();
      if (r.outcome !== 'accepted') try { localStorage.setItem(KEY, Date.now()); } catch (e) {}
    };
    d.querySelector('[data-x]').onclick = () => { hide(); try { localStorage.setItem(KEY, Date.now()); } catch (e) {} };
  });
  addEventListener('appinstalled', hide);
})();

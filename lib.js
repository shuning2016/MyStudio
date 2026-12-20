/* 素材库组件：简单版、专业版、素材库页共用。
   MyLib.mount(el)            整个管理界面
   MyLib.pick({kinds,...})    弹窗选素材 → Promise<[{asset, frame}]>（取消为 []）
   MyLib.saveText / saveJob   存提示词、存生成结果
   原文件在 Mac：本机页面直接读；手机先看缩略图，要看原片时请 Mac 临时传一份。 */
(() => {
const KIND = {image: '图片', video: '视频', audio: '音频', prompt: '提示词', skill: 'skill', other: '其他'};
const LOCAL = ['127.0.0.1', 'localhost'].includes(location.hostname);
const PART = 3.9 * 1024 * 1024, MAX_BYTES = 380 * 1024 * 1024;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const size = n => n == null ? '' : n > 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1e3)) + ' KB';
const secs = d => d == null ? '' : d >= 60 ? `${Math.floor(d / 60)} 分 ${Math.round(d % 60)} 秒` : `${Math.round(d * 10) / 10} 秒`;
const isText = a => a.kind === 'prompt' || a.kind === 'skill';
const wait = ms => new Promise(r => setTimeout(r, ms));

/* ---------- 接口 ---------- */
async function call(url, body, raw) {
  const h = raw ? {'Content-Type': 'application/octet-stream'} : body ? {'Content-Type': 'application/json'} : {};
  let r;
  try { r = await fetch(url, body ? {method: 'POST', headers: h, body: raw ? body : JSON.stringify(body)} : {headers: h, cache: 'no-store'}); }
  catch (e) { throw new Error(LOCAL ? '连不上本机服务，请确认 server.py 在运行' : '网络不通，请稍后再试'); }
  const d = await r.json().catch(() => ({error: `服务器返回异常（HTTP ${r.status}）`}));
  if (r.status === 401) { if (window.FUOFUO_LOGIN) window.FUOFUO_LOGIN(d.login); throw new Error('请先登录 fuofuo.com'); }
  if (!r.ok) throw new Error(d.error || '请求失败');
  return d;
}
const post = b => call('/api/library', b);
const get = q => call('/api/library?' + new URLSearchParams(q));

/* 只读拍摄日期（EXIF DateTimeOriginal，没有就用 DateTime），给片尾字卡用；地点等其他信息不读。读不到返回 '' */
async function exifDate(file) {
  try {
    const v = new DataView(await file.slice(0, 262144).arrayBuffer());
    if (v.byteLength < 4 || v.getUint16(0) !== 0xFFD8) return '';
    for (let o = 2; o + 10 < v.byteLength;) {
      const m = v.getUint16(o), len = v.getUint16(o + 2);
      if ((m & 0xFF00) !== 0xFF00) return '';
      if (m === 0xFFE1 && v.getUint32(o + 4) === 0x45786966) {
        const t = o + 10, le = v.getUint16(t) === 0x4949, u16 = p => v.getUint16(t + p, le), u32 = p => v.getUint32(t + p, le);
        const str = p => { let s = ''; for (let k = 0; k < 19 && t + p + k < v.byteLength; k++) s += String.fromCharCode(v.getUint8(t + p + k)); return s; };
        const scan = (ifd, tag) => { const r = {}; for (let i = 0, n = u16(ifd); i < n; i++) { const e = ifd + 2 + i * 12, g = u16(e); if (g === 0x8769) r.sub = u32(e + 8); if (g === tag) r.val = str(u32(e + 8)); } return r; };
        const a = scan(u32(4), 0x0132), b = a.sub ? scan(a.sub, 0x9003) : {}, d = /^(\d{4}):(\d\d):(\d\d)/.exec(b.val || a.val || '');
        return d && d[1] >= '1990' ? `${d[1]}-${d[2]}-${d[3]}` : '';
      }
      o += 2 + len;
    }
  } catch (e) {}
  return '';
}
/* 照片在浏览器里重新存一遍：去掉拍摄地点等隐私信息，方向摆正；PNG / WebP 原样保留 */
async function prepare(file) {
  if (!/\.(jpe?g|heic|heif)$/i.test(file.name) && !/image\/(jpeg|heic|heif)/.test(file.type)) return file;
  const img = new Image(); const u = URL.createObjectURL(file);
  try {
    await new Promise((ok, bad) => { img.onload = ok; img.onerror = () => bad(new Error(`「${file.name}」打不开，请先转成 JPG`)); img.src = u; });
    const k = Math.min(1, 4096 / Math.max(img.naturalWidth, img.naturalHeight)), c = document.createElement('canvas');
    c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    const b = await new Promise(ok => c.toBlob(ok, 'image/jpeg', .93));
    if (!b) throw new Error(`「${file.name}」太大，处理不了`);
    return new File([b], file.name.replace(/\.\w+$/, '') + '.jpg', {type: 'image/jpeg'});
  } finally { URL.revokeObjectURL(u); }
}
async function sendParts(file, onProgress) {
  const f = await prepare(file);
  if (!f.size) throw new Error(`「${file.name}」是空文件`);
  if (f.size > MAX_BYTES) throw new Error(`「${file.name}」超过 380 MB`);
  const parts = [];
  for (let i = 0; i < f.size; i += PART) {
    const b = f.slice(i, i + PART); let err;
    for (let n = 0; n < 3; n++) {   // 手机网络抖动：单块重试，不用整个重传
      try { parts.push((await call('/api/library', b, true)).url); err = null; break; } catch (e) { err = e; await wait(800 * (n + 1)); }
    }
    if (err) throw err;
    onProgress?.(Math.min(1, (i + PART) / f.size));
  }
  return {filename: f.name, parts, size: f.size};
}

/* ---------- 弹窗 ---------- */
function dialog(html, wide) {
  const d = document.createElement('dialog'); d.className = 'xl-dlg' + (wide ? ' wide' : ''); d.innerHTML = html;
  document.body.append(d); d.addEventListener('close', () => d.remove()); d.showModal();
  d.$ = s => d.querySelector(s);
  return d;
}
function ask(title, text, yes) {
  return new Promise(ok => {
    const d = dialog(`<h2>${esc(title)}</h2><p>${esc(text)}</p><div class="foot"><button class="xl-btn" data-n>取消</button><button class="xl-btn main" data-y>${esc(yes)}</button></div>`);
    let r = false; d.$('[data-n]').onclick = () => d.close(); d.$('[data-y]').onclick = () => { r = true; d.close(); };
    d.addEventListener('close', () => ok(r));
  });
}
// 固定分区（角色、场景、成品）排在最前面，按这个顺序；其余按名字
const SYS_ORDER = ['角色', '场景', '成品', '成品/照片视频', '成品/动画'];
const sortName = (a, b) => (a.sys ? SYS_ORDER.indexOf(a.sys) : 99) - (b.sys ? SYS_ORDER.indexOf(b.sys) : 99) || a.name.localeCompare(b.name, 'zh');
const SYS_TIP = {'角色': '做视频、动画时从这里挑人物', '场景': '做动画时可以直接选这里的场景', '成品': '做好的视频和动画'};
const sysId = (fs, path) => (fs.find(f => f.sys === path) || {}).id || '';
function folderOptions(fs, sel, skip) {   // skip：移动文件夹时，自己和下级不能选
  const out = [`<option value="">素材库（最外层）</option>`];
  const walk = (p, n) => fs.filter(f => (f.parent || '') === p && f.id !== skip).sort(sortName).forEach(f => {
    out.push(`<option value="${f.id}" ${f.id === sel ? 'selected' : ''}>${'　'.repeat(n)}└ ${esc(f.name)}</option>`); walk(f.id, n + 1); });
  walk('', 0); return out.join('');
}
/* 表单弹窗：run(values) 成功才关；失败把原因写在弹窗里，填的内容不丢 */
function form(title, fields, yes, run, extra = '') {
  return new Promise(ok => {
    const d = dialog(`<h2>${esc(title)}</h2><div class="xl-msg bad" data-err hidden></div>` + fields.map(f =>
      `<label>${esc(f.label)}</label>` + (f.options ? `<select data-k="${f.k}">${f.options}</select>`
        : f.area ? `<textarea data-k="${f.k}" class="${f.big ? 'big' : ''}" placeholder="${esc(f.ph || '')}">${esc(f.v || '')}</textarea>`
        : `<input type="text" data-k="${f.k}" maxlength="80" value="${esc(f.v || '')}" placeholder="${esc(f.ph || '')}">`)).join('')
      + `<div class="foot">${extra}<span class="sp"></span><button class="xl-btn" data-n>取消</button><button class="xl-btn main" data-y>${esc(yes)}</button></div>`);
    let res = null;
    d.$('[data-n]').onclick = () => d.close();
    d.$('[data-y]').onclick = async () => {
      const v = {}; d.querySelectorAll('[data-k]').forEach(e => v[e.dataset.k] = e.value);
      d.$('[data-y]').disabled = true;
      try { res = await run(v) || true; d.close(); }
      catch (e) { d.$('[data-err]').textContent = e.message; d.$('[data-err]').hidden = false; d.$('[data-y]').disabled = false; }
    };
    d.addEventListener('close', () => ok(res)); form.last = d;
  });
}

/* ---------- 看 / 改一个素材 ---------- */
function media(a, url) {
  if (a.kind === 'image') return `<img src="${esc(url)}" alt="${esc(a.name)}">`;
  if (a.kind === 'video') return `<video src="${esc(url)}" controls playsinline></video>`;
  if (a.kind === 'audio') return `<audio src="${esc(url)}" controls></audio>`;
  return `<span style="padding:16px">这种文件不能预览，可以下载</span>`;
}
async function detail(id, fs, opt = {}) {
  let a = await get({id}); const trash = a.deleted != null;
  const meta = [KIND[a.kind], a.w ? `${a.w}×${a.h}` : '', secs(a.dur), size(a.size), a.source, new Date(a.created * 1000).toLocaleDateString()].filter(Boolean).join(' · ');
  return new Promise(ok => {
    const d = dialog(`<h2>${esc(a.name)}</h2><div class="sub">${esc(meta)}</div><div class="xl-msg bad" data-err ${a.error ? '' : 'hidden'}>${esc(a.error)}</div>
      ${isText(a) ? '' : '<div class="prev" style="margin-top:8px"></div>'}
      ${trash ? (isText(a) ? `<textarea class="big" readonly style="margin-top:8px">${esc(a.text)}</textarea>` : '') : `<label>名字</label><input type="text" data-k="name" maxlength="80" value="${esc(a.name)}">
      ${isText(a) ? `<label>内容</label><textarea class="big" data-k="text">${esc(a.text)}</textarea>` : ''}
      <label>备注</label><textarea data-k="note" placeholder="比如：哪里好、适合用在什么片子">${esc(a.note)}</textarea>
      <label>放在哪个文件夹</label><select data-k="folder">${folderOptions(fs, a.folder)}</select>`}
      <div class="foot">${trash ? `<button class="xl-btn bad" data-purge>彻底删除</button><span class="sp"></span><button class="xl-btn" data-x>关闭</button><button class="xl-btn main" data-restore>恢复</button>`
        : `<button class="xl-btn bad" data-del>删除</button>${isText(a) ? '' : '<button class="xl-btn" data-rep>换文件</button><button class="xl-btn" data-dl hidden>下载</button>'}
           ${opt.use && ['image', 'video', 'audio', 'prompt', 'skill'].includes(a.kind) && a.status === 'ready' ? '<button class="xl-btn" data-use>用来做视频</button>' : ''}
           <span class="sp"></span><button class="xl-btn" data-x>关闭</button><button class="xl-btn main" data-save>保存修改</button>`}</div>`);
    let changed = false, open = true;
    const err = e => { d.$('[data-err]').textContent = e.message || e; d.$('[data-err]').hidden = false; };
    const on = (s, f) => { const b = d.$(s); if (b) b.onclick = async () => { b.disabled = true; try { await f(); } catch (e) { err(e); } finally { b.disabled = false; } }; };
    const done = async p => { await p; changed = true; d.close(); };
    d.addEventListener('close', () => { open = false; ok(changed); });
    on('[data-x]', () => d.close());
    on('[data-save]', () => { const v = {op: 'edit', id}; d.querySelectorAll('[data-k]').forEach(e => v[e.dataset.k] = e.value); return done(post(v)); });
    on('[data-del]', async () => { if (await ask('删除这个素材？', '会先放进回收站，30 天内可以恢复。', '删除')) await done(post({op: 'delete', id})); });
    on('[data-restore]', () => done(post({op: 'restore', id})));
    on('[data-purge]', async () => { if (await ask('彻底删除？', '原文件会从 Mac 上删掉，不能恢复。', '彻底删除')) await done(post({op: 'purge', id})); });
    on('[data-use]', () => { location.href = 'simple.html?use=' + id; });
    on('[data-rep]', async () => { const f = (await choose(a.kind === 'image' ? 'image/*' : a.kind === 'video' ? 'video/*' : a.kind === 'audio' ? 'audio/*' : '', false))[0]; if (!f) return;
      const b = d.$('[data-rep]'); const up = await sendParts(f, p => b.textContent = `上传 ${Math.round(p * 100)}%`); await done(post({op: 'replace_file', id, ...up})); });
    const prev = d.$('.prev'); if (!prev) return;
    const show = url => { prev.innerHTML = media(a, url); const b = d.$('[data-dl]'); if (b) { b.hidden = false;
      b.onclick = () => { const l = document.createElement('a'); l.href = url; l.download = `${a.name}.${a.ext}`; l.target = '_blank'; l.rel = 'noopener'; l.click(); }; } };
    if (a.status !== 'ready') { prev.innerHTML = `<span style="padding:16px">${a.status === 'failed' ? '这个文件没有存成功，请删除后重新上传' : '等 Mac 处理…'}</span>`; return; }
    if (LOCAL) return show(`/api/library/file?id=${id}&v=${a.updated}`);
    if (a.url) return show(a.url);
    prev.innerHTML = `${a.thumb ? `<img src="${esc(a.thumb)}" alt="">` : ''}${trash ? '' : '<button class="xl-btn" style="margin:10px;color:#2A3646" data-open>看原文件</button>'}`;
    if (!trash) d.$('[data-open]').onclick = async e => {
      const b = e.target; b.disabled = true; b.textContent = '正在从家里的 Mac 取…';
      try {
        let x = await post({op: 'open', id});
        for (let i = 0; i < 40 && open && !x.url; i++) { await wait(3000); x = await get({id}); if (x.error && !x.busy) throw new Error(x.error); }
        if (!open) return; if (!x.url) throw new Error('Mac 没有回应，可能没开机或没联网，稍后再试');
        show(x.url);
      } catch (er) { err(er); b.disabled = false; b.textContent = '再试一次'; }
    };
  });
}
function choose(accept, multiple) {
  return new Promise(ok => { const i = document.createElement('input'); i.type = 'file'; i.accept = accept; i.multiple = multiple; i.style.display = 'none';
    document.body.append(i); i.onchange = () => { ok([...i.files]); i.remove(); }; i.addEventListener('cancel', () => { ok([]); i.remove(); }); i.click(); });
}

/* ---------- 浏览界面 ---------- */
function mount(el, opt = {}) {   // opt.pick={kinds,max,frames,onChange}：选择模式；opt.use：详情里显示「用来做视频」
  const P = opt.pick, kinds = P?.kinds || Object.keys(KIND);
  const S = {folder: '', start: P?.start || '', q: '', kind: '', trash: false, assets: [], folders: [], more: false, sel: [], ups: [], seq: 0};
  el.classList.add('xl');
  el.innerHTML = `<div class="xl-row"><input type="search" class="search" placeholder="搜名字、备注、提示词内容" aria-label="搜索素材">
      ${kinds.some(k => ['image', 'video', 'audio', 'other'].includes(k)) ? '<button class="xl-btn main" data-a="up">上传文件</button>' : ''}
      ${kinds.includes('prompt') ? '<button class="xl-btn" data-a="prompt">写提示词</button>' : ''}${kinds.includes('skill') ? '<button class="xl-btn" data-a="skill">写 skill</button>' : ''}
      <button class="xl-btn" data-a="folder">新建文件夹</button>${P ? '' : '<button class="xl-btn" data-a="trash">回收站</button>'}</div>
    ${kinds.length > 1 ? '<div class="xl-chips"></div>' : ''}<div class="xl-crumb"></div><div data-msg></div><div class="xl-folders"></div><div class="xl-grid"></div><div data-more style="text-align:center;margin-top:10px"></div>`;
  const $ = s => el.querySelector(s); let timer, errText = '';
  const alive = () => el.isConnected;

  async function load(more) {
    const n = ++S.seq;
    try {
      const d = await get({folder: S.folder, q: S.q, kind: S.kind || (P ? kinds.join(',') : ''), trash: S.trash ? 1 : 0, offset: more ? S.assets.length : 0});
      if (n !== S.seq) return;   // 后发的请求先回来时，丢掉旧结果
      S.assets = more ? [...S.assets, ...d.assets] : d.assets; S.folders = d.folders; S.more = d.more; errText = '';
      if (S.start) { const id = sysId(S.folders, S.start); S.start = ''; if (id) { S.folder = id; return load(); } }   // 打开时直接进某个分区
      if (S.folder && !S.folders.some(f => f.id === S.folder)) { S.folder = ''; return load(); }
    } catch (e) { if (n !== S.seq) return; errText = e.message; }
    draw();
    clearTimeout(timer);
    if (alive() && S.assets.length <= 60 && S.assets.some(a => a.busy || a.status === 'pending')) timer = setTimeout(() => alive() && load(), 3000);
  }
  function msgs() {
    $('[data-msg]').innerHTML = (errText ? `<div class="xl-msg bad">${esc(errText)} <button class="xl-pill" data-retry>重试</button></div>` : '')
      + S.ups.map(u => `<div class="xl-msg ${u.err ? 'bad' : ''}">${u.err ? `「${esc(u.name)}」没传上：${esc(u.err)}` : `正在上传「${esc(u.name)}」 ${Math.round(u.p * 100)}%<div class="xl-bar"><i style="width:${u.p * 100}%"></i></div>`}</div>`).join('');
    const r = $('[data-retry]'); if (r) r.onclick = () => load();
  }
  function card(a) {
    const n = S.sel.findIndex(x => x.asset.id === a.id), can = a.status === 'ready';
    const sub = a.status === 'failed' ? `<span style="color:var(--red-d)">${esc(a.error || '失败')}</span>` : !can ? '等 Mac 处理…' : a.busy && !P ? '处理中…'
      : isText(a) ? `${a.chars} 字` : [secs(a.dur), size(a.size)].filter(Boolean).join(' · ');
    const frames = P?.frames && a.kind === 'video' && can;
    return `<div class="xl-item ${n >= 0 ? 'on' : ''}"><button data-id="${a.id}" style="padding:0;text-align:left;width:100%" ${P && !can ? 'disabled' : ''}>
      <span class="pic ${isText(a) ? 'txt' : ''}" ${a.thumb ? `style="background-image:url('${esc(a.thumb)}')"` : ''}>${a.thumb ? '' : isText(a) ? esc(a.snippet) : KIND[a.kind]}</span>
      <span class="inf" style="display:block"><span class="nm">${esc(a.name)}</span><span class="mt">${sub}</span></span></button>
      ${a.thumb || isText(a) ? `<span class="xl-pill tag" style="${isText(a) ? 'left:auto;right:6px;top:78px' : ''}">${KIND[a.kind]}</span>` : ''}${n >= 0 ? `<span class="num">${n + 1}</span>` : ''}
      ${frames ? `<span class="xl-fr"><button data-fr="first" data-id="${a.id}">用开头画面</button><button data-fr="last" data-id="${a.id}">用结尾画面</button></span>` : ''}</div>`;
  }
  function draw() {
    msgs();
    if ($('.xl-chips')) { $('.xl-chips').innerHTML = ['', ...kinds].map(k => `<button class="${S.kind === k ? 'on' : ''}" data-kind="${k}">${k ? KIND[k] : '全部'}</button>`).join('');
      el.querySelectorAll('[data-kind]').forEach(b => b.onclick = () => { S.kind = b.dataset.kind; load(); }); }
    const path = []; for (let f = S.folders.find(x => x.id === S.folder); f; f = S.folders.find(x => x.id === f.parent)) path.unshift(f);
    $('.xl-crumb').innerHTML = S.trash ? '<button data-go="">‹ 返回素材库</button><b>回收站</b><span>30 天后自动彻底删除</span>' : S.q ? `<b>搜索「${esc(S.q)}」</b><span>（全部文件夹）</span>`
      : (path.length ? '<button data-go="">素材库</button>' : '<b>素材库</b>') + path.map((f, i) => ' › ' + (i === path.length - 1 ? `<b>${esc(f.name)}</b>` : `<button data-go="${f.id}">${esc(f.name)}</button>`)).join('');
    el.querySelectorAll('[data-go]').forEach(b => b.onclick = () => { S.folder = b.dataset.go; S.trash = false; load(); });
    const sub = S.trash || S.q ? [] : S.folders.filter(f => (f.parent || '') === S.folder).sort(sortName);
    $('.xl-folders').innerHTML = sub.map(f => `<div class="xl-folder ${f.sys ? 'sys' : ''}"><button class="open" data-f="${f.id}" title="${esc(SYS_TIP[f.sys] || f.name)}">${f.sys ? {'角色': '🧑', '场景': '🏞️', '成品': '🎬', '成品/照片视频': '📷', '成品/动画': '🎨'}[f.sys] : '📁'} ${esc(f.name)}</button>${f.sys ? '' : `<button class="more" data-fm="${f.id}" aria-label="管理文件夹 ${esc(f.name)}">⋯</button>`}</div>`).join('');
    $('.xl-folders').hidden = !sub.length;
    el.querySelectorAll('[data-f]').forEach(b => b.onclick = () => { S.folder = b.dataset.f; load(); });
    el.querySelectorAll('[data-fm]').forEach(b => b.onclick = () => editFolder(S.folders.find(f => f.id === b.dataset.fm)));
    $('.xl-grid').innerHTML = S.assets.map(card).join('');
    if (!S.assets.length && !sub.length && !errText) $('.xl-grid').innerHTML = `<div class="xl-empty" style="grid-column:1/-1">${S.trash ? '<b>回收站是空的</b>' : S.q || S.kind ? '<b>没有找到</b>换个词或类型试试' : `<b>这里还没有素材</b>${kinds.includes('image') ? '上传照片、视频、音乐，或把生成好的视频存进来' : '点上面的按钮新建'}`}</div>`;
    $('[data-more]').innerHTML = S.more ? '<button class="xl-btn">再显示一些</button>' : ''; if (S.more) $('[data-more] button').onclick = () => load(true);
    el.querySelectorAll('.xl-item button').forEach(b => b.onclick = async () => {
      const a = S.assets.find(x => x.id === b.dataset.id);
      if (P) return toggle(a, b.dataset.fr);
      try { if (await detail(a.id, S.folders, opt)) load(); } catch (e) { errText = e.message; msgs(); }
    });
    const t = $('[data-a=trash]'); if (t) t.hidden = S.trash;
  }
  function toggle(a, frame) {
    const f = frame || 'first', i = S.sel.findIndex(x => x.asset.id === a.id);
    if (i >= 0 && (!frame || S.sel[i].frame === f)) S.sel.splice(i, 1);
    else if (i >= 0) S.sel[i].frame = f;
    else { if (P.max === 1) S.sel = []; if (S.sel.length >= P.max) return alert(`最多选 ${P.max} 个`); S.sel.push({asset: a, frame: f}); }
    P.onChange(S.sel); draw();
  }
  async function editFolder(f) {
    const p = form('管理文件夹', [{k: 'name', label: '名字', v: f.name}, {k: 'parent', label: '放在哪里', options: folderOptions(S.folders, f.parent, f.id)}], '保存修改',
      v => post({op: 'folder_edit', id: f.id, ...v}), '<button class="xl-btn bad" data-del>删除文件夹</button>');
    const d = form.last;
    d.$('[data-del]').onclick = async () => {
      if (!await ask(`删除「${f.name}」？`, '里面的子文件夹也会删掉；文件会放进回收站，30 天内可以恢复。', '删除文件夹')) return;
      try { await post({op: 'folder_delete', id: f.id}); d.close(); load(); } catch (e) { d.$('[data-err]').textContent = e.message; d.$('[data-err]').hidden = false; }
    };
    if (await p) load();
  }
  async function upload(files) {
    const folder = S.folder; S.trash = false;
    for (const f of files) {
      const txt = /\.(md|txt)$/i.test(f.name), u = {name: f.name, p: 0}; S.ups.push(u); msgs();
      try {
        if (txt && (kinds.includes('skill') || kinds.includes('prompt'))) {   // 文字文件：存成能直接编辑的 skill / 提示词
          const kind = !kinds.includes('prompt') || (kinds.includes('skill') && /skill|^---\s*\nname:/i.test(f.name + '\n' + (await f.slice(0, 300).text()))) ? 'skill' : 'prompt';
          await post({op: 'add_text', kind, name: f.name.replace(/\.\w+$/, ''), text: await f.text(), folder, source: '上传'});
        } else await post({op: 'add_file', folder, ...await sendParts(f, p => { u.p = p; msgs(); })});
        S.ups.splice(S.ups.indexOf(u), 1);
      } catch (e) { u.err = e.message; }
      await load();
    }
  }
  const acts = {
    up: async () => { const fs = await choose(P ? kinds.filter(k => ['image', 'video', 'audio'].includes(k)).map(k => k + '/*').join(',') : '', true); if (fs.length) { S.ups = S.ups.filter(u => !u.err); upload(fs); } },
    folder: async () => { if (await form('新建文件夹', [{k: 'name', label: '名字', ph: '例如：日本行、配乐、好镜头'}], '新建', v => post({op: 'folder_add', parent: S.folder, ...v}))) load(); },
    trash: () => { S.trash = true; S.q = ''; $('.search').value = ''; load(); },
  };
  for (const k of ['prompt', 'skill']) acts[k] = async () => { if (await textForm(k, '', S.folders, S.folder)) load(); };
  el.querySelectorAll('[data-a]').forEach(b => b.onclick = () => acts[b.dataset.a]());
  $('.search').oninput = e => { clearTimeout(S.t); S.t = setTimeout(() => { S.q = e.target.value.trim(); S.trash = false; load(); }, 300); };
  if (kinds.includes('image') || kinds.includes('audio')) {   // 电脑上可以直接拖文件进来
    el.ondragover = e => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); el.classList.add('drop'); } };
    el.ondragleave = e => { if (!el.contains(e.relatedTarget)) el.classList.remove('drop'); };
    el.ondrop = e => { el.classList.remove('drop'); if (e.dataTransfer.files.length) { e.preventDefault(); upload([...e.dataTransfer.files]); } };
  }
  draw(); $('.xl-grid').innerHTML = '<div class="xl-empty" style="grid-column:1/-1">正在打开素材库…</div>'; load();
  return {reload: () => load(), state: S, upload};
}
const textForm = (kind, text, fs, folder) => form(kind === 'skill' ? '写 skill' : '存提示词', [
  {k: 'name', label: '名字', v: text ? text.slice(0, 20) : ''}, {k: 'text', label: '内容', area: 1, big: 1, v: text, ph: kind === 'skill' ? '写给 AI 导演的规则，例如：镜头怎么动、什么画风、什么不能出现' : '下次还想用的想法或提示词'},
  {k: 'folder', label: '放在哪个文件夹', options: folderOptions(fs, folder)}], '保存', v => post({op: 'add_text', kind, ...v}));

function pick({kinds, max = 1, frames = false, title = '从素材库选', start = ''}) {
  return new Promise(ok => {
    const d = dialog(`<h2>${esc(title)}</h2><div data-b></div><div class="xl-pickbar"><button class="xl-btn" data-n>取消</button><button class="xl-btn main" data-y disabled>选好了</button></div>`, true);
    let sel = [], res = [];
    mount(d.$('[data-b]'), {pick: {kinds, max, frames, start, onChange: s => { sel = s; d.$('[data-y]').disabled = !s.length; d.$('[data-y]').textContent = s.length > 1 ? `选好了（${s.length}）` : '选好了'; }}});
    d.$('[data-n]').onclick = () => d.close(); d.$('[data-y]').onclick = () => { res = sel; d.close(); };
    d.addEventListener('close', () => ok(res));
  });
}
async function saveText(kind, text) { const d = await get({folder: '-'}); return textForm(kind, text, d.folders, ''); }
async function saveJob(job, n, name, hd, anime) {   // 默认放进「成品」：动画放动画，其他放照片视频
  const d = await get({folder: '-'});
  return form('存入素材库', [{k: 'name', label: '名字', v: name}, {k: 'folder', label: '放在哪个文件夹', options: folderOptions(d.folders, sysId(d.folders, anime ? '成品/动画' : '成品/照片视频'))}], '存入', v => post({op: 'from_job', job, n, hd, ...v}));
}
async function savePlate(job, loc, name) {   // 动画里画好的场景存进「场景」，下次做动画直接选
  const d = await get({folder: '-'});
  return form('存为场景', [{k: 'name', label: '名字', v: name}, {k: 'folder', label: '放在哪个文件夹', options: folderOptions(d.folders, sysId(d.folders, '场景'))}], '存入', v => post({op: 'from_plate', job, loc, ...v}));
}
window.MyLib = {mount, pick, saveText, saveJob, savePlate, exifDate, asset: id => get({id}), KIND, LOCAL};
})();

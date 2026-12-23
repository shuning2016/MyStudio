"""真浏览器测更新：手机上存着旧版 lib.js 时，发布新版后传照片不报错（2026-12-23 MyLib.exifDate is not a function）。
本机静态服务，不连外部服务。运行：python3 tests/sw_update_test.py"""
import _cleanup  # noqa: F401,E402
import http.server, importlib.util, os, sys, threading, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('cdp', os.path.expanduser('~/My Projects/Python projects/MyReader/tests/cdp.py'))
cdp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cdp)
ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')

NEW_SW, NEW_LIB = (ROOT / 'sw.js').read_text(), (ROOT / 'lib.js').read_text()
OLD_LIB = NEW_LIB.replace('savePlate, exifDate,', 'savePlate,'); assert OLD_LIB != NEW_LIB
# 出事时的旧规则：脚本缓存优先
OLD_SW = """const CACHE='mystudio-v26-2026-12-19-anime';
self.addEventListener('install',e=>e.waitUntil(caches.open(CACHE).then(c=>c.addAll(['/simple.html','/lib.js'])).then(()=>self.skipWaiting())));
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',e=>{const u=new URL(e.request.url);if(u.origin!==location.origin||u.pathname.startsWith('/api/')||e.request.mode==='navigate')return;
e.respondWith(caches.match(e.request).then(h=>h||fetch(e.request)))});"""
site = {'/sw.js': OLD_SW, '/lib.js': OLD_LIB}

class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a): super().__init__(*a, directory=str(ROOT))
    def log_message(self, *a): pass
    def end_headers(self): self.send_header('Cache-Control', 'public, max-age=0, must-revalidate'); super().end_headers()
    def do_GET(self):
        p = self.path.split('?')[0]
        body = '{}' if p.startswith('/api/') else site.get(p)
        if body is None: return super().do_GET()
        b = body.encode(); self.send_response(200)
        self.send_header('Content-Type', 'application/json' if p.startswith('/api/') else 'text/javascript'); self.send_header('Content-Length', str(len(b)))
        self.end_headers(); self.wfile.write(b)

PORT = 8796; URL = f'http://127.0.0.1:{PORT}/simple.html'
srv = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
HAS = "document.readyState==='complete'&&!!window.MyLib&&typeof MyLib.exifDate==='function'"
# 走页面真正的「添加照片」输入框
ADD = """(async()=>{window.__al=[];window.alert=m=>__al.push(m);const c=document.createElement('canvas');c.width=640;c.height=480;c.getContext('2d').fillRect(0,0,640,480);
const b=await new Promise(r=>c.toBlob(r,'image/jpeg',.9)),n=S.photos.length;const el=document.getElementById('file');
await el.onchange({target:{files:[new File([b],'a.jpg',{type:'image/jpeg'})],value:''}});return JSON.stringify([S.photos.length-n,__al])})()"""
def go(ws):
    ws.call('Page.navigate', url=URL); time.sleep(1); cdp.wait(ws, "document.readyState==='complete'&&!!window.MyLib", 20)

p, ws = cdp.launch(390, 900, 2)
try:
    go(ws); cdp.wait(ws, '!!navigator.serviceWorker.controller', 10)
    site['/lib.js'] = NEW_LIB; go(ws)
    check('复现：旧缓存规则下发布了新 lib.js，页面拿到的还是旧的', cdp.ev(ws, 'typeof MyLib.exifDate') == 'undefined')
    r = cdp.ev(ws, ADD); check('就算拿到旧脚本，照片也照样加得上、不弹错', r == '[1,[]]', r)
    site['/sw.js'] = NEW_SW; go(ws)
    check('发布修复后打开一次页面，自动换成新脚本', cdp.wait(ws, HAS, 20))
    time.sleep(1.5); r = cdp.ev(ws, ADD); check('换新后传照片正常', r == '[1,[]]', r)
    site['/lib.js'] = NEW_LIB + '\nwindow.__later=1;'; go(ws)
    check('以后只改 lib.js、忘了改版本号，也马上拿到新的', cdp.ev(ws, 'window.__later') == 1)
    time.sleep(.5); srv.shutdown(); srv.server_close(); go(ws)
    check('断网时页面和脚本照样从缓存打开', cdp.ev(ws, 'window.__later') == 1 and cdp.ev(ws, "!!document.getElementById('file')"))
finally:
    p.terminate()
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

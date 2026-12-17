"""PWA 检查：python3 tests/pwa_check.py http://127.0.0.1:8790/
依赖 MyReader/tests/cdp.py（标准库 CDP 驱动）。检查清单、可安装性、SW 缓存、离线打开。"""
import sys, time, json, importlib.util, os
spec = importlib.util.spec_from_file_location('cdp', os.path.expanduser('~/My Projects/Python projects/MyReader/tests/cdp.py'))
cdp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cdp)
url = sys.argv[1]
p, ws = cdp.launch(412, 915, 2)
ok = True
try:
    ws.call('Page.navigate', url=url)
    cdp.wait(ws, "document.readyState==='complete'", 20)
    ready = cdp.wait(ws, "navigator.serviceWorker.controller!==null", 30)
    if not ready:   # 第一次加载 SW 刚装上，刷新一次让它接管
        ws.call('Page.reload'); time.sleep(2); ready = cdp.wait(ws, "navigator.serviceWorker.controller!==null", 30)
    print('SW 接管页面:', ready); ok &= ready
    man = ws.call('Page.getAppManifest')
    print('清单错误:', man.get('errors')); ok &= not man.get('errors')
    inst = ws.call('Page.getInstallabilityErrors')
    print('可安装性错误:', inst.get('installabilityErrors')); ok &= not inst.get('installabilityErrors')
    keys = cdp.ev(ws, "caches.keys().then(async ks=>{const out={};for(const k of ks){out[k]=(await (await caches.open(k)).keys()).map(r=>new URL(r.url).pathname)};return out})")
    print('缓存:', json.dumps(keys, ensure_ascii=False))
    cached = sum(keys.values(), [])
    bad = [u for u in cached if u.startswith('/api/') or u.endswith('.mp4')]
    print('误缓存接口/视频:', bad); ok &= not bad
    ws.call('Network.enable'); ws.call('Network.emulateNetworkConditions', offline=True, latency=0, downloadThroughput=-1, uploadThroughput=-1)
    ws.call('Page.reload'); time.sleep(3)
    title = cdp.ev(ws, "document.title"); has = cdp.ev(ws, "!!document.getElementById('go')")
    print('离线打开:', title, '生成按钮存在', has); ok &= bool(has)
finally:
    p.kill()
print('PWA 检查', '通过' if ok else '未通过'); sys.exit(0 if ok else 1)

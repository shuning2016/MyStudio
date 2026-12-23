"""真浏览器点停止：照片视频页和动画页都写明在等什么、停得下来（2026-12-23）。内存数据库，不联网。截图 /tmp/mv_stop_*.png
运行：python3 tests/stop_ui_test.py"""
import _cleanup  # noqa: F401,E402
import base64, http.server, importlib.util, json, os, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ['MYVIDEO_WORKER'] = '0'
import server                                     # noqa: E402
from _mvqueue import LocalDB, LocalBlob           # noqa: E402
spec = importlib.util.spec_from_file_location('cdp', os.path.expanduser('~/My Projects/Python projects/MyReader/tests/cdp.py'))
cdp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cdp)
ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')

tmp = Path(tempfile.mkdtemp()); server.TOKEN, server.BASE = 'tok', 'https://compass.test'
server.LOCAL_DB = server.LIB_DB = db = LocalDB(':memory:'); server.LOCAL_BLOB = LocalBlob(tmp / 'req', tmp / 'out')
PORT = 8795; srv = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), server.Handler); threading.Thread(target=srv.serve_forever, daemon=True).start()
WHY = '连不上 Compass：换到能用 Compass 的网络后会自动开始（还没提交，没有扣费）'
seg = lambda i, st, **k: dict(i=i, first=None, last=None, duration=5, status=st, key=f'k{i}', **k)
task = lambda st, *segs: dict(tool='veo', name='Veo 3.1', n=1, resolution='720p', duration=10, ratio='9:16', usd_est=2, status=st, progress='0/2', segs=list(segs))
SB = dict(photos=[], beats={'none': '河边散步'}, keys=['none'], style='x', music_zh='', tool='veo', reason='', title='t')
def add(jid, status, params, tasks, err=None):
    now = time.time(); db.q('INSERT INTO MyVideoJob (id,created,updated,status,prompt,params,tasks,error) VALUES (?,?,?,?,?,?,?,?)', [jid, now, now, status, '河边散步', json.dumps(params), json.dumps(tasks), err])
    return jid
P = dict(mode='storyboard', duration=5, sound='music', tools=['veo'], resolution='720p', ratio='9:16', count=1, n_images=0, storyboard=SB)
a = add('20261223-000001-aaaaaa', 'queued', P, [task('queued', seg(0, 'queued'), seg(1, 'queued'))], WHY)
b = add('20261223-000002-bbbbbb', 'running', P, [task('running', seg(0, 'running', task_id='x'), seg(1, 'queued'))])
c = add('20261223-000003-cccccc', 'plan_queued', dict(P, storyboard=None), [])
d = add('20261223-000004-dddddd', 'queued', dict(mode='anime', style_key='C', duration=15, ratio='16:9', roster={}, storyboard=None), [dict(task('queued', seg(0, 'queued')), anime=True)], WHY)
e = add('20261223-000005-eeeeee', 'running', dict(mode='anime', style_key='C', duration=15, ratio='16:9', roster={}, storyboard=dict(title='鸭川')), [dict(task('running', seg(0, 'running', task_id='y'), seg(1, 'queued')), anime=True)])
st = lambda j: db.q('SELECT status FROM MyVideoJob WHERE id=?', [j])[0][0]['status']
shot = lambda n: Path(f'/tmp/mv_stop_{n}.png').write_bytes(base64.b64decode(ws.call('Page.captureScreenshot', format='png')['data']))
vis = lambda s: f"!!document.querySelector('{s}')?.offsetWidth"
def go(page, j):
    ws.call('Page.navigate', url='about:blank'); ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/{page}.html#job={j}'); cdp.wait(ws, "document.readyState==='complete'", 20)
    cdp.ev(ws, 'window.__a=[];window.confirm=()=>true;window.alert=m=>__a.push(m);1')

p, ws = cdp.launch(390, 900, 2)
try:
    go('simple', a)
    check('排队卡住：写明在等什么，不只转圈', cdp.wait(ws, "$('waitWhy').offsetHeight>0&&$('waitWhy').textContent.includes('连不上 Compass')&&!$('jobInfo').textContent.includes('等 Mac 接单')", 10))
    check('有停止按钮，够大好点，不横向溢出', cdp.ev(ws, "$('stopBtn').offsetHeight>=44&&document.documentElement.scrollWidth<=innerWidth"))
    cdp.ev(ws, "$('resCard').scrollIntoView();1"); shot('1_wait')
    cdp.ev(ws, "$('stopBtn').click();1")
    check('点停止：回到确认分镜，写明没扣费', cdp.wait(ws, "!$('sbCard').hidden&&$('sbBody').textContent.includes('没有扣费')&&$('resCard').hidden", 10) and st(a) == 'planned', cdp.ev(ws, 'JSON.stringify(__a)')); cdp.ev(ws, "$('sbCard').scrollIntoView();1"); shot('2_back')
    go('simple', b); cdp.wait(ws, vis('#stopBtn'), 10); cdp.ev(ws, "$('stopBtn').click();1")
    check('生成中停止：显示已停止和会计费的段，按钮收起', cdp.wait(ws, "$('results').textContent.includes('已停止')&&$('results').textContent.includes('照常计费')&&$('stopBtn').hidden", 10) and st(b) == 'failed', cdp.ev(ws, "$('results').textContent")); shot('3_stopped')
    check('历史里进行中的有停止、做完的有删除', cdp.wait(ws, f"!!document.querySelector('[data-hstop=\"{c}\"]')&&!!document.querySelector('[data-hdel=\"{b}\"]')", 10))
    go('simple', c); check('写分镜时也能停', cdp.wait(ws, vis('#planStop'), 10)); cdp.ev(ws, "$('planStop').click();1"); check('停下来了', cdp.wait(ws, "$('sbBody').textContent.includes('停止')&&!!$('sbRetry')", 10) and st(c) == 'plan_failed')
    ACT = "document.querySelector('[data-stop]').click();$('cfY').click();1"
    go('anime', d); check('动画排队卡住：写明原因、有停止', cdp.wait(ws, vis('[data-stop]') + "&&$('wait').textContent.includes('连不上 Compass')", 10), cdp.ev(ws, "$('wait').textContent")); shot('4_anime')
    cdp.ev(ws, ACT); check('动画停下来了', cdp.wait(ws, "$('c4').textContent.includes('已停止')", 10) and st(d) == 'failed', st(d))
    go('anime', e); check('动画生成中有且只有一个停止按钮', cdp.wait(ws, vis('#c4 [data-stop]'), 10) and cdp.ev(ws, "[...document.querySelectorAll('[data-stop]')].filter(x=>x.offsetWidth).length") == 1)
    cdp.ev(ws, ACT); check('生成中的动画停下来了', cdp.wait(ws, "$('c4').textContent.includes('照常计费')&&!document.querySelector('#c4 [data-stop]')", 10) and st(e) == 'failed'); shot('5_anime_stopped')
    check('没有弹错误', cdp.ev(ws, '__a.length') == 0, cdp.ev(ws, 'JSON.stringify(__a)'))
finally:
    p.kill(); srv.shutdown()
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

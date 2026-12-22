"""故障场景：防重复扣费、付费视频不丢、任务不卡死。假服务，不花钱。运行：python3 tests/robust_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import copy, json, os, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _compass, _core, worker                    # noqa: E402
from _mvqueue import LocalDB                       # noqa: E402
from pipeline import Pipeline, probe               # noqa: E402
from _plan import new_plan_job                      # noqa: E402
from _job import read_job                           # noqa: E402
from planner import Planner                        # noqa: E402
from fakes import FakeCompassAI, FakeVideo, Resp   # noqa: E402
from media_fixture import sample_mp4               # noqa: E402

ok = True
def check(name, fn):
    global ok
    try: r = fn(); good, extra = r if isinstance(r, tuple) else (r, '')
    except Exception as e: good, extra = False, f'{type(e).__name__}: {e}'
    ok &= bool(good); print('✅' if good else '❌', name, extra)

def tasks_for(tool='seedance', dur=5, sound='silent'):
    return _core.make_tasks(_core.plan(dict(tools=[tool], image_count=0, resolution='720p', duration=dur, ratio='16:9', sound=sound)))

def pipe(v, get=None, music=None, **k):
    return Pipeline(base='b', token='t', submit=v.submit, check=k.get('check', v.check), get=get or (lambda u: sample_mp4(2, True)),
                    outdir=k.get('out') or tempfile.mkdtemp(), publish=lambda t, l, s: 'x://' + Path(l).name, log=lambda *a: None,
                    check_s=0, sleep=lambda s: None, make_music=music)

# 1 查询接口报错 ≠ 视频失败
def http_err(tool, code):
    def f():
        old = _compass.requests
        class R:
            RequestException = old.RequestException
            get = post = staticmethod(lambda *a, **k: Resp(code, {'retcode': 40200, 'message': 'balance not enough'}))
        _compass.requests = R
        try: return False, str(_compass.check('b', 't', tool, 'id'))
        except Exception as e: return True, type(e).__name__
        finally: _compass.requests = old
    return f
for tool in ('kling', 'seedance', 'veo'):
    check(f'{tool} 查询返回 402：当作暂时出错，不判失败', http_err(tool, 402))

# 2 提交前必须已写库
def saved_before():
    v, seen, t = FakeVideo(), [], tasks_for()
    db = {}
    orig = v.submit
    def submit(*a): seen.append(db['t'][0]['segs'][0]['status']); return orig(*a)
    v.submit = submit
    pipe(v).run('A', t, 'x', '16:9', [], save=lambda: db.update(t=copy.deepcopy(t)))
    return seen == ['submitting'], str(seen)
check('提交前数据库里已是 submitting（重启不会重复提交）', saved_before)

# 3 查询长时间出错后恢复
def long_outage():
    v, t, n = FakeVideo(), tasks_for(), [0]
    def chk(*a):
        n[0] += 1
        if n[0] < 100: raise RuntimeError('402')
        return v.check(*a)
    pipe(v, check=chk).run('B', t, 'x', '16:9', [], save=lambda: None)
    return t[0]['status'] == 'done', t[0]['status']
check('查询连续出错 99 次后恢复：视频仍能取回', long_outage)

# 4 下载失败会重试，不丢付费视频
def dl():
    v, t, n = FakeVideo(), tasks_for(), [0]
    def get(u):
        n[0] += 1
        if n[0] < 3: raise IOError('网络断了')
        return sample_mp4(2, True)
    pipe(v, get=get).run('C', t, 'x', '16:9', [], save=lambda: None)
    return t[0]['status'] == 'done' and len(v.calls) == 1, t[0]['status']
check('下载失败两次后重试成功，且没有重新提交', dl)
def dl_bad():
    v, t, n = FakeVideo(), tasks_for(), [0]
    def get(u): n[0] += 1; return b'<Error>expired</Error>' if n[0] < 2 else sample_mp4(2, True)
    pipe(v, get=get).run('D', t, 'x', '16:9', [], save=lambda: None)
    return t[0]['status'] == 'done' and probe(t[0]['local'])['dur'], str(n[0])
check('下载到的不是视频（错误页）会重试，不当成片', dl_bad)

# 5 两单同时跑，配乐不串
def cross():
    v, gate = FakeVideo(), threading.Event()
    a, b = tasks_for(sound='music'), tasks_for(sound='silent')
    prompts = []
    def chk(base, tok, tool, tid):
        if tid == 'tid-1' and not gate.is_set(): return {'status': 'running'}
        return v.check(base, tok, tool, tid)
    p = pipe(v, check=chk, music=lambda pr, s: prompts.append(pr) or (_ for _ in ()).throw(RuntimeError('假')))
    p.sleep = lambda s: time.sleep(.02)
    th = threading.Thread(target=lambda: p.run('E', a, 'x', '16:9', [], save=lambda: None, music='AAA')); th.start()
    while not v.calls: time.sleep(.01)
    p.run('F', b, 'x', '16:9', [], save=lambda: None); gate.set(); th.join(30)
    return prompts == ['AAA'] and not b[0].get('warn'), str(prompts)
check('两单同时生成：有配乐的和无声的互不影响', cross)

# 6 拼接后、写库前崩溃
def crash_stitch():
    v, t, out, hit = FakeVideo(), tasks_for('veo', 14), tempfile.mkdtemp(), [0]
    snap = {}
    def save():
        if t[0]['status'] in ('done', 'mixing') and not hit[0]: hit[0] = 1; raise RuntimeError('崩溃')
        snap['t'] = copy.deepcopy(t)
    try: pipe(v, out=out).run('G', t, 'x', '16:9', [], save=save)
    except RuntimeError: pass
    n, t2 = len(v.calls), snap['t']
    pipe(v, out=out).run('G', t2, 'x', '16:9', [], save=lambda: None)
    return t2[0]['status'] == 'done' and len(v.calls) == n, f"{t2[0]['status']} {t2[0].get('error')}"
check('拼接完还没写库就重启：能接着完成，不重新提交', crash_stitch)

# 7 Worker：意外异常后任务有结局
class Blob:
    def __init__(s): s.files = {}
    def put(s, p, d, c, ttl_days=None): s.files['https://b/' + p] = d; return 'https://b/' + p
    def delete(s, u): pass
def mk(get=None, db=None, ai=None, v=None):
    db, blob = db or LocalDB(':memory:'), Blob(); v = v or FakeVideo()
    g = get or (lambda u: blob.files.get(u) or sample_mp4(2, True))
    return db, blob, v, worker.Worker(db, blob, 'b', 't', tempfile.mkdtemp(), http_get=g, submit=v.submit, check=v.check, poll_s=0,
                                      check_s=0, log=lambda *a: None, planner=ai or Planner('b', 't', post=FakeCompassAI().post, claude_key='personal', retry_s=0), retry_s=0)
def wait(w):
    for _ in range(600):
        if not w.active: return
        time.sleep(.02)
def img_fail():
    db, blob, v, w = mk(get=lambda u: (_ for _ in ()).throw(IOError('取不到')))
    j = new_plan_job({'prompt': 'x', 'images': ['data:image/jpeg;base64,/9j/'], 'duration': 5}, db, blob)
    try: w.tick()
    except Exception: pass
    wait(w); s = read_job(db, j['id'])
    return s['status'] == 'plan_failed' and s['error'], s['status']
check('取照片失败：分镜任务显示失败，不会永远转圈', img_fail)
def plan_boom():
    class P:
        def storyboard(self, *a): raise KeyError('x')
    db, blob, v, w = mk(ai=P()); j = new_plan_job({'prompt': 'x', 'duration': 5}, db, blob)
    w.tick(); wait(w); s = read_job(db, j['id']); return s['status'] == 'plan_failed', s['status']
check('写分镜时程序异常：显示失败，不会永远转圈', plan_boom)
def db_blip():
    db, blob, v, w = mk(); j = new_plan_job({'prompt': 'x', 'duration': 5, 'tools': ['seedance'], 'auto': True, 'sound': 'silent'}, db, blob)
    q, bad = db.q, [0]
    def flaky(sql, args=()):
        if v.calls and 'UPDATE MyVideoJob' in sql and bad[0] < 2: bad[0] += 1; raise IOError('Turso 断了一下')
        return q(sql, args)
    db.q = flaky; w.tick(); wait(w); s = read_job(db, j['id'])
    return s['status'] == 'done' and len(v.calls) == 1, f"{s['status']} 提交 {len(v.calls)} 次"
check('拿到任务 ID 后数据库断了一下：照常完成，只提交一次', db_blip)
def boot():
    db, blob, v, w = mk(); q, bad = db.q, [0]
    def flaky(sql, args=()):
        if bad[0] < 2: bad[0] += 1; raise IOError('开机时没网')
        return q(sql, args)
    db.q = flaky; stop = threading.Event(); th = threading.Thread(target=w.loop, args=(stop,), daemon=True); th.start()
    time.sleep(.5); alive = th.is_alive(); stop.set(); return alive
check('开机时没网：取件员不会退出，网络好了继续', boot)

# Seedance 用首尾帧时只收 ratio=adaptive（2026-12-18 线上被拒 InvalidParameter.TaskTypeConstraint）
import base64 as _b64, subprocess as _sp
from pipeline import ffmpeg_bin as _ff
with tempfile.TemporaryDirectory() as _td:
    _f = os.path.join(_td, 'a.jpg'); _sp.run([_ff(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=1080x1920', '-frames:v', '1', _f], check=True)
    _img = open(_f, 'rb').read()
_sent = {}
class _R:
    status_code = 200; text = '{}'
    def json(self): return {'id': 'x'}
_orig = _compass.requests.post
_compass.requests.post = lambda url, **k: (_sent.update(k['json']), _R())[1]
try:
    _compass.submit('b', 't', dict(tool='seedance', ratio='3:4', duration=8, resolution='720p', audio=False), 'p', '3:4', [_img, _img])
finally:
    _compass.requests.post = _orig
_w, _h = _compass.image_size(_b64.b64decode(_sent['content'][1]['image_url']['url'].split(',')[1]))
check('Seedance 首尾帧：比例发 adaptive，照片先裁成 3:4', lambda: _sent['ratio'] == 'adaptive' and (_w, _h) == (1080, 1440))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

"""停止按钮 + 「配乐连不上 Compass 不拦 Muse 拍视频」（2026-12-23）。不联网、不花钱。
运行：python3 tests/stop_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import worker, _redo                              # noqa: E402
from _mvqueue import LocalDB                      # noqa: E402
from fakes import FakeCompassAI, FakeVideo        # noqa: E402
from media_fixture import sample_mp4              # noqa: E402
from planner import Planner                       # noqa: E402
from _confirm import confirm                      # noqa: E402
from _job import read_job                         # noqa: E402
from _jobs import handle_post, delete_job         # noqa: E402
from _plan import new_plan_job                    # noqa: E402
from pipeline import ffmpeg_bin, probe                        # noqa: E402
import _museapp as M                              # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')
def raises(fn, exc):
    try: fn()
    except exc as e: return str(e) or 'x'
    return ''
stop = lambda db, jid: handle_post(db, dict(op='stop', id=jid))
def until(fn, s=60):
    end = time.time() + s
    while time.time() < end:
        if fn(): return True
        time.sleep(.02)
    return False
class RT:   # 小工具
    class Blob:
        def __init__(self): self.files = {}
        def put(self, pathname, data, ct, ttl_days=None):
            u = f'https://blob.test/{pathname}?n={len(self.files)}'; self.files[u] = data; return u
        def delete(self, urls):
            for u in urls: self.files.pop(u, None)
    class Video(FakeVideo):
        def __init__(self): super().__init__(); self.full = []
        def submit(self, base, token, task, *a): self.full.append(task); return super().submit(base, token, task, *a)
    @staticmethod
    def jpeg_url(color):
        f = Path(tempfile.mkdtemp()) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=600x800', '-frames:v', '1', str(f)], check=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()
    @staticmethod
    def setup():
        db, blob, vid, ai = LocalDB(':memory:'), RT.Blob(), RT.Video(), FakeCompassAI()
        clip = sample_mp4(5, False)
        w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=lambda u: blob.files[u] if u in blob.files else clip, submit=vid.submit, check=vid.check,
                          poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                          planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
        return db, blob, vid, ai, w
    @staticmethod
    def drain(w): w.tick(); until(lambda: not w.active, 600)
    R = staticmethod(lambda db, jid, **k: _redo.request(db, jid, dict(id=jid, n=0, **k), 30, read_job))
def planned(n=3, dur=20):
    db, blob, vid, ai, w = RT.setup()
    j = new_plan_job({'prompt': '鸭川散步', 'images': [RT.jpeg_url(c) for c in ('red', 'green', 'blue')[:n]], 'duration': dur}, db, blob); RT.drain(w)
    return db, blob, vid, ai, w, j['id']

# ---------- 1 这次的情况：连不上 Compass，一直排队 ----------
db, blob, vid, ai, w, jid = planned(1, 10)
w.check_compass = True; w.compass_reach = lambda: '连不上 Compass：403'
confirm(db, jid, {'tools': ['veo']}); RT.drain(w); j = read_job(db, jid)
check('Veo 连不上 Compass：排队并写明原因', j['status'] == 'queued' and '连不上 Compass' in j['error'] and not vid.full, j)
j = stop(db, jid)
check('停止：马上回到确认那一步，说清没扣费', j['status'] == 'planned' and j['tasks'] == [] and '没有扣费' in j['error'] and j['params']['storyboard'], (j['status'], j['error']))
RT.drain(w); check('停止后 Mac 不再去做', read_job(db, jid)['status'] == 'planned' and not vid.full)
check('已经停了再点：说明不用停', '不用停' in raises(lambda: stop(db, jid), PermissionError))

# ---------- 2 换成自己的 Muse：连不上 Compass 也照样拍，只是先没配乐，之后能补 ----------
confirm(db, jid, {'tools': ['museapp']}); w.submit = w.pipe.submit = vid.submit; w.check = w.pipe.check = vid.check   # 用假的视频接口代替 Muse
RT.drain(w); j = read_job(db, jid); t = j['tasks'][0]
check('Muse 的视频不再被配乐拦住：拍完出片，说明没配乐', t['status'] == 'done' and t.get('music_missed') and '配乐没生成成功' in t['warn'] and '连不上 Compass' in t['warn'] and t['video'], (j['status'], j['error'], t.get('warn'), t.get('error')))
_ = RT.R(db, jid, op='add_music'); RT.drain(w); t = read_job(db, jid)['tasks'][0]
check('补配乐时还是连不上：成片不动、写明原因、还能再点', t['status'] == 'done' and t.get('music_missed') and '配乐没补上' in (t.get('redo_error') or '') and not t.get('restitch') and not t.get('music_add'), t.get('redo_error'))
w.compass_reach = lambda: ''
RT.R(db, jid, op='add_music'); RT.drain(w); t = read_job(db, jid)['tasks'][0]
check('连上后补配乐：成片有声音，提示去掉', t.get('music') == 'ok' and not t.get('music_missed') and not t.get('redo_error') and '配乐没生成' not in (t.get('warn') or '') and probe(t['local'])['audio'], (t.get('music'), t.get('warn'), t.get('redo_error')))
check('不缺配乐的不给补', '不用补' in raises(lambda: RT.R(db, jid, op='add_music'), ValueError))
nc = w.needs_compass
check('要不要 Compass 的判断', not nc({'params': {'sound': 'music'}, 'tasks': [{'tool': 'museapp'}]}, 'gen') and nc({'params': {'sound': 'music'}, 'tasks': [{'tool': 'museapp'}, {'tool': 'veo'}]}, 'gen')
      and nc({'params': {}, 'tasks': [{'tool': 'museapp', 'segs': [{'takes': [{'status': 'queued', 'tool': 'kling'}]}]}]}, 'redo') and not nc({'params': {}, 'tasks': [{'tool': 'museapp', 'segs': [{'takes': [{'status': 'queued', 'tool': 'museapp'}]}]}]}, 'redo'))

# ---------- 3 生成到一半停：线程退出、不再提交、已提交的说明会计费 ----------
db, blob, vid, ai, w, jid = planned()
w.check = w.pipe.check = lambda *a: {'status': 'running'}
w.pipe.check_s = .02
confirm(db, jid, {'tools': ['veo'], 'duration': 20}); w.tick()
check('（准备）有段在生成', until(lambda: any(s.get('task_id') for t in read_job(db, jid)['tasks'] for s in t.get('segs') or [])))
j = stop(db, jid); n = len(vid.full); t = j['tasks'][0]
check('生成中停止：任务结束并标明已停止', j['status'] == 'failed' and t['stopped'] and '照常计费' in t['error'] and all(s['status'] in ('unknown', 'skipped') for s in t['segs']), (j['status'], t['error']))
check('任务号留着，可以核对', any(s.get('task_id') for s in t['segs']))
check('Mac 上那条线程退出', until(lambda: not w.active, 30))
time.sleep(.2); j2 = read_job(db, jid)
check('退出时没有把停止改回去，也没有再提交', j2 == dict(j, worker_online=j2['worker_online']) and len(vid.full) == n)
check('停止后可以删', delete_job(db, jid)['status'] == 'deleted')

# ---------- 4 卡在写提示词这种长步骤里停：立刻生效；马上再提交也有人做 ----------
db, blob, vid, ai, w, jid = planned()
gate = threading.Event(); real = w.planner.compile
def slow(*a, **k): gate.wait(60); return real(*a, **k)
w.planner.compile = slow
confirm(db, jid, {}); w.tick(); until(lambda: read_job(db, jid)['status'] == 'running' or w.active)
time.sleep(.3); j = stop(db, jid); check('Mac 正卡着：页面上立刻停下', j['status'] == 'planned', j['status'])
confirm(db, jid, {}); w.tick(); check('旧的还没退出：新的先排队，不会丢', read_job(db, jid)['status'] == 'queued')
gate.set(); check('旧的退出', until(lambda: not w.active)); n = len(vid.full); check('旧的没有提交任何视频', n == 0, n)
w.planner.compile = real; RT.drain(w); j = read_job(db, jid)
check('重新确认的那次照常做完，每段只提交一次', j['status'] == 'done' and len(vid.full) == len(j['tasks'][0]['segs']), (j['status'], len(vid.full)))

# ---------- 5 重做中停：原片不动 ----------
video = j['tasks'][0]['video']; w.check = lambda *a: {'status': 'running'}; w.check_s = .02
q = RT.R(db, jid, op='quote', seg=0, mode='kling'); RT.R(db, jid, op='redo', seg=0, mode='kling', note='慢一点', expect=q['usd']); w.tick()
until(lambda: any(x['status'] == 'running' for s in read_job(db, jid)['tasks'][0]['segs'] for x in s.get('takes') or []))
j = stop(db, jid); t = j['tasks'][0]
check('重做中停止：原来的成片还在、整单还是完成', j['status'] == 'done' and t['video'] == video and t['status'] == 'done' and any(x['status'] == 'unknown' for x in t['segs'][0]['takes']), j['status'])
check('重做线程退出', until(lambda: not w.active, 30)); check('状态没被改回去', read_job(db, jid)['status'] == 'done')

# ---------- 6 拍完正在拼接配乐：不让停；几个模型一起做时只停没拍完的 ----------
def put(tasks, status='running'):
    db.q('UPDATE MyVideoJob SET status=?, tasks=? WHERE id=?', [status, json.dumps(tasks), jid])
seg = lambda st, **k: dict(i=0, status=st, duration=5, **k)
put([dict(tool='kling', name='k', n=1, status='mixing', segs=[seg('done')])]); check('正在配乐：说明马上好、不停', '马上就好' in raises(lambda: stop(db, jid), PermissionError))
put([dict(tool='kling', name='k', n=1, status='mixing', segs=[seg('done')]), dict(tool='veo', name='v', n=1, status='running', segs=[seg('running', task_id='x')])])
j = stop(db, jid); check('一条拍完、一条没拍完：拍完的接着拼，没拍完的停', j['status'] == 'queued' and j['tasks'][0]['status'] == 'mixing' and j['tasks'][1]['stopped'], j['status'])
check('（剩下的只差拼接，不用等 Compass）', not nc(dict(params={}, tasks=j['tasks']), 'gen'))

# ---------- 6b 停止后：已经做好的拼给用户看（2027-01-02：重做好三段时点停止，三段白做） ----------
db2, blob2, vid2, ai2, w2, jid2 = planned(); w2.submit = w2.pipe.submit = vid2.submit; rel = set(); w2.planner.review = lambda *a, **k: dict(verdict='good', summary='', issues=[])
w2.check = w2.pipe.check = lambda b, t, tool, tid: vid2.check(b, t, tool, tid) if tid in rel else {'status': 'running'}
w2.pipe.check_s = w2.check_s = .02; w2.pipe.scout = None
J2 = lambda: read_job(db2, jid2); T2 = lambda: J2()['tasks'][0]
confirm(db2, jid2, {'tools': ['museapp'], 'sound': 'silent'}); w2.tick(); until(lambda: len(vid2.full) == 3); rel |= {'tid-1', 'tid-2'}
check('（准备）两段拍好、一段还在拍', until(lambda: J2()['tasks'] and [s['status'] for s in T2()['segs']] == ['done', 'done', 'running']), T2().get('segs'))
j = stop(db2, jid2); check('停止：交给 Mac 把拍好的两段拼起来', j['status'] == 'redo_queued' and j['tasks'][0]['partial'] == dict(state='queued', segs=[0, 1]) and '拼成一条' in j['tasks'][0]['error'], j['status'])
until(lambda: not w2.active); n = len(vid2.full); w2.check_compass = True; w2.compass_reach = lambda: '连不上'; RT.drain(w2); t = T2()
check('拼好了：能看，整单还是已停止，没有再提交；连不上 Compass 也能拼', J2()['status'] == 'failed' and t['stopped'] and t['video'] and t['partial']['state'] == 'done' and 9 < probe(t['local'])['dur'] < 11 and len(vid2.full) == n, (J2()['status'], t.get('partial')))
check('拼好之后可以删', delete_job(db2, jid2)['status'] == 'deleted')
db2, blob2, vid2, ai2, w2, jid2 = planned(); w2.submit = w2.pipe.submit = vid2.submit; w2.planner.review = lambda *a, **k: dict(verdict='good', summary='', issues=[]); w2.pipe.scout = None
w2.check = w2.pipe.check = vid2.check; confirm(db2, jid2, {'tools': ['museapp'], 'sound': 'silent'}); RT.drain(w2); v0 = T2()['video']; n = len(vid2.full); rel = {f'tid-{n + 1}'}; w2.check_s = .02
w2.check = lambda b, t, tool, tid: vid2.check(b, t, tool, tid) if tid in rel else {'status': 'running'}
RT.R(db2, jid2, op='redo', segs=[0, 1, 2], mode='museapp', note='慢一点'); w2.tick(); tk = lambda: [(s['takes'] or [{}])[-1]['status'] for s in T2()['segs']]
check('（准备）重做好一段、两段还在做', until(lambda: tk() == ['done', 'running', 'running']), tk())
j = stop(db2, jid2); check('重做中停止：重做好的那段接着拼进去', j['status'] == 'redo_queued' and j['tasks'][0]['restitch'] and [s['takes'][-1]['status'] for s in j['tasks'][0]['segs']] == ['done', 'failed', 'failed'], j['status'])
until(lambda: not w2.active); n = len(vid2.full); RT.drain(w2); t = T2()
check('成片换成新的，没有再提交', J2()['status'] == 'done' and t['video'] != v0 and [s.get('pick', 0) for s in t['segs']] == [1, 0, 0] and not t.get('restitch') and len(vid2.full) == n, (J2()['status'], [s.get('pick') for s in t['segs']]))
t.update(restitch=True); db2.q("UPDATE MyVideoJob SET status='redoing', tasks=? WHERE id=?", [json.dumps([t]), jid2]); j = stop(db2, jid2)
check('正在拼时再点停止：真的停，留「重试拼接」', j['status'] == 'done' and not j['tasks'][0]['restitch'] and '重试拼接' in j['tasks'][0]['redo_error'], j['status'])

# ---------- 7 Muse：撤回，迟到的成品不收 ----------
M.ensure(db); now = time.time()
for rid, st in (('mu-' + 'a' * 16, 'waiting'), ('mu-' + 'b' * 16, 'working')):
    db.q("INSERT INTO MyVideoMuse (id, created, updated, status, prompt, duration, ratio, claimed, beat, test, flags, events, deliveries) VALUES (?,?,?,?,'p',5,'16:9',?,?,0,'{}','[]','{}')", [rid, now, now, st, now, now])
put([dict(tool='museapp', name='m', n=1, status='running', segs=[seg('running', task_id='mu-' + 'a' * 16), dict(seg('running', task_id='mu-' + 'b' * 16), i=1), dict(seg('queued'), i=2)])])
j = stop(db, jid); t = j['tasks'][0]
check('Muse 停止：不说会计费', '计费' not in t['error'] and j['status'] == 'failed', t['error'])
check('Muse 那边撤回：不再给它', M.next_job(db, None)['job'] is None)
check('Muse 迟到交回：不收', raises(lambda: M.finish(db, dict(op='done', id='mu-' + 'b' * 16, video_url='https://x.test/aaaaaaaa.mp4')), LookupError))

print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

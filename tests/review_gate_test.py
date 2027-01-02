"""质检闭环（2026-12-22）：成片复核有严重问题就不算「完成」（needs_fix）；Muse 我的账号（不花钱）自动按问题重做最多 2 轮；
复核和写提示词用不同的模型；verdict 只按保留下来的问题推；动画试拍。假接口 + ffmpeg 真视频，不连外部服务。
运行：python3 tests/review_gate_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import copy, json, os, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'api'), str(ROOT / 'tests')]
import _qc, _redo, _core                         # noqa: E402
import planner as P                             # noqa: E402
from planner import Planner                     # noqa: E402
from pipeline import Pipeline, scout_pick       # noqa: E402
from _mvqueue import LocalDB                    # noqa: E402
from _job import read_job                       # noqa: E402
from _jobs import delete_job                    # noqa: E402
from media_fixture import sample_mp4            # noqa: E402
from fakes import Resp                          # noqa: E402

fails = []
def check(name, ok, info=''):
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else f'  {info}')); ok or fails.append(name)


def raises(fn, exc, word=''):
    try:
        fn(); return False
    except exc as e:
        return word in str(e)


HIGH = dict(seg=1, t=1.0, frames=[1.0], severity='high', type='人物', desc='第 1 段妈妈的脸变了', fix='保持脸型和发型')
LOW = dict(seg=2, t=6.0, frames=[6.0], severity='low', type='调色', desc='第 2 段稍暗', fix='亮一点')
R_HIGH = dict(verdict='redo', summary='有硬伤', issues=[HIGH, LOW], model='claude-opus-5-5')
R_LOW = dict(verdict='minor', summary='小瑕疵', issues=[LOW], model='claude-opus-5-5')
R_OK = dict(verdict='good', summary='没问题', issues=[], model='claude-opus-5-5')

# ======================= 1 结论只按问题推 =======================
check('verdict：有严重→redo，只有轻微→minor，没有→good', (_qc.verdict_of([HIGH, LOW]), _qc.verdict_of([LOW]), _qc.verdict_of([])) == ('redo', 'minor', 'good'))
done = lambda **k: dict(dict(status='done', tool='kling', segs=[{}]), **k)
check('一条成片：有严重问题 → needs_fix', _qc.gate(done(review=R_HIGH)) == 'needs_fix')
check('模型说 redo 但没有严重问题：不信，算通过', _qc.gate(done(review=dict(R_LOW, verdict='redo'))) == 'ok')
check('模型说 good 但有严重问题：不信，算待处理', _qc.gate(done(review=dict(R_HIGH, verdict='good'))) == 'needs_fix')
check('复核没做成 / 没复核：标「未复核」，不拦', _qc.gate(done(review=dict(error='满了'))) == 'unreviewed' and _qc.gate(done()) == 'unreviewed')
check('用户定稿了：算通过', _qc.gate(done(review=R_HIGH, final=1)) == 'ok')
check('还没出片：没有结论', _qc.gate(dict(status='failed', review=R_HIGH)) is None)
check('整单：有一条待处理就是 needs_fix；都好 done；都没出片 failed',
      _qc.job_status([done(review=R_OK), done(review=R_HIGH)]) == 'needs_fix' and _qc.job_status([done(review=R_LOW), dict(status='failed')]) == 'done'
      and _qc.job_status([dict(status='failed')]) == 'failed')
check('needs_fix 不是进行中：不在任何 BUSY 里', all(_qc.NEEDS_FIX not in b for b in (__import__('_jobs').BUSY, __import__('_anime').BUSY)))
check('只有 Muse 我的账号算免费工具', _qc.free('museapp') and not _qc.free('muse') and not _qc.free('kling'))

# ======================= 2 复核模型、证据、动画不查机位跳变 =======================
check('成片复核先用 Opus 5.5，和写导演提示词的首选不同', P.STEP_MODELS['成片复核'][0] == 'claude-opus-5-5' and P.STEP_MODELS['成片复核'][0] != P.STEP_MODELS['导演提示词'][0], P.STEP_MODELS)
sent = []; answer = {}
def post(url, headers=None, json=None, timeout=None):
    sent.append('\n'.join(c.get('text', '') for c in json['messages'][0]['content'] if c['type'] == 'text'))
    return Resp(200, {'content': [{'type': 'text', 'text': __import__('json').dumps(answer, ensure_ascii=False)}], 'stop_reason': 'end_turn', 'usage': {'input_tokens': 10, 'output_tokens': 10}})
pl = Planner('b', 't', claude_key='personal', post=post, retry_s=0, log=lambda *a: None)
v = Path(tempfile.mkdtemp()) / 'v.mp4'; v.write_bytes(sample_mp4(5, False))
segs = [dict(duration=5, beat='走过来', local=str(v))]
answer.update(verdict='good', summary='s', issues=[dict(seg=1, t=3.5, frames=[3.38, 3.62], severity='high', type='人物', desc='脸变了', fix='x')])
r = pl.review(v, '想法', {}, segs, [])
check('模型说 good 但留下了严重问题：verdict 改成 redo', r['verdict'] == 'redo' and len(r['issues']) == 1, r)
check('复核结果记下实际用的模型', r.get('model') == 'claude-opus-5-5', r.get('model'))
answer.update(verdict='redo', issues=[dict(seg=1, t=3.5, frames=[], severity='high', type='人物', desc='没依据', fix='x')])
r = pl.review(v, '想法', {}, segs, [])
check('严重问题因为没依据被丢掉：verdict 跟着变成 good', r['verdict'] == 'good' and not r['issues'] and r['dropped'] == 1, r)
check('照片视频：仍查接缝处的景别/机位跳变', '景别或机位有没有突然跳' in sent[-1] and '相邻两段是不是同样景别' in sent[-1])
pl.review(v, '想法', {'shots': [{'sec': 5}]}, segs, [])
check('动画（逐镜硬切）：不把机位/景别跳变算接缝问题', '景别或机位有没有突然跳' not in sent[-1] and '相邻两段是不是同样景别' not in sent[-1] and '逐镜硬切' in sent[-1], sent[-1][:600])

px = Planner('b', 't', claude_key='personal', codex='/x', retry_s=0, log=lambda *a: None)
def full(*a): raise P.PlanError('用量上限：明天恢复')
px._chat_once = full; px._chat_codex = lambda m, c, s: '{"issues": []}'
check('复核时 Claude 用满了：换 PX 后备，并记下是 PX', px.chat([], step='成片复核') == '{"issues": []}' and px.last_model == 'px:gpt-6.3-astra')
check('看图、写分镜没有后备：Claude 用满了照旧直接报错', raises(lambda: px.chat([], step='看图'), P.PlanError, '用量上限'))

# ======================= 3 接口认识 needs_fix =======================
db = LocalDB(':memory:')
def put(jid, status, tasks, mode='storyboard'):
    db.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks) VALUES (?,?,?,?,?,?,?)',
         [jid, time.time(), time.time(), status, 'x', json.dumps({'mode': mode}), json.dumps(tasks)])
seg = lambda i: dict(i=i, duration=5, status='done', local='/nonexistent', first=i, last=i + 1)
T1 = lambda **k: dict(dict(tool='kling', name='可灵', n=1, status='done', resolution='1080p', segs=[seg(0), seg(1)], review=copy.deepcopy(R_HIGH), qc='needs_fix'), **k)
put('20261222-100000-aaaaaa', 'needs_fix', [T1()])
q = _redo.request(db, '20261222-100000-aaaaaa', dict(op='quote', n=0, segs=[0], mode='kling', issues=[0]), 30, read_job)
check('待处理的成片：能按问题报价', q['usd'] > 0 and q['tool'] == 'kling', q)
j = _redo.request(db, '20261222-100000-aaaaaa', dict(op='redo', n=0, segs=[0], mode='kling', issues=[0], expect=q['usd']), 30, read_job)
check('待处理的成片：能按问题重做（排队给 Mac）', j['status'] == 'redo_queued' and j['tasks'][0]['segs'][0]['takes'][-1]['issues'][0]['desc'] == HIGH['desc'])
put('20261222-100000-bbbbbb', 'needs_fix', [T1()])
j = _redo.request(db, '20261222-100000-bbbbbb', dict(op='issue_add', n=0, seg=1, desc='我也觉得暗'), 30, read_job)
check('记一条自己的问题：状态还是待处理，不会变成完成', j['status'] == 'needs_fix', j['status'])
j = _redo.request(db, '20261222-100000-bbbbbb', dict(op='finalize', n=0), 30, read_job)
check('用户定稿（接受现状）：整单变成完成', j['status'] == 'done' and j['tasks'][0]['qc'] == 'ok', j['status'])
j = _redo.request(db, '20261222-100000-bbbbbb', dict(op='reopen', n=0), 30, read_job)
check('取消定稿：又回到待处理', j['status'] == 'needs_fix', j['status'])
check('待处理的可以从列表里删掉', delete_job(db, '20261222-100000-bbbbbb')['status'] == 'deleted')
put('20261222-100000-cccccc', 'held', [dict(T1(), status='held', review=None, qc=None, scout=dict(seg=0, state='ask'), segs=[seg(0), dict(seg(1), status='held')]),
                                       T1(n=2)])
j = _redo.request(db, '20261222-100000-cccccc', dict(op='scout', n=0, go=False), 30, read_job)
check('试拍停下后不拍了：另一条成片有严重问题 → 整单待处理', j['status'] == 'needs_fix', j['status'])
import _anime                                    # noqa: E402
check('动画：待处理的也能「换个模型再做」', "st not in ('failed', 'done', 'needs_fix')" in (ROOT / 'api/_anime.py').read_text(encoding='utf-8'))
w_src = (ROOT / 'worker.py').read_text(encoding='utf-8'); a_src = (ROOT / 'animator.py').read_text(encoding='utf-8')
check('清理缓存时待处理和完成一样对待', "'needs_fix'" in w_src.split('def cleanup_cache')[1].split('def start')[0] and "'needs_fix'" in a_src.split('def cleanup')[1])

# ======================= 4 Mac：复核定结局 + Muse 自动重做 =======================
import worker                                   # noqa: E402
from _plan import new_plan_job                  # noqa: E402
from _confirm import confirm                    # noqa: E402
from fakes import FakeCompassAI, FakeVideo      # noqa: E402
import base64, subprocess                       # noqa: E402
from pipeline import ffmpeg_bin                 # noqa: E402


class RT:
    """照片、假存储、等 Mac 做完（和 redo_test 一样）。"""
    class FakeBlob:
        def __init__(self): self.files = {}
        def put(self, pathname, data, ct, ttl_days=None):
            u = f'https://blob.test/{pathname}?n={len(self.files)}'; self.files[u] = data; return u
        def delete(self, urls):
            for u in urls: self.files.pop(u, None)

    @staticmethod
    def jpeg_url(color):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'a.jpg'
            subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=600x800', '-frames:v', '1', str(f)], check=True)
            return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()

    @staticmethod
    def drain(w):
        w.tick(); time.sleep(.05)
        for _ in range(6000):
            if not w.active: return
            time.sleep(0.05)

    @staticmethod
    def R(db, jid, **k):
        return _redo.request(db, jid, dict(id=jid, n=0, **k), 30, read_job)


class Video(FakeVideo):
    def __init__(self): super().__init__(); self.full = []
    def submit(self, base, token, task, prompt, ratio, images):
        self.full.append(dict(task=task, prompt=prompt)); return super().submit(base, token, task, prompt, ratio, images)
    def check(self, base, token, tool, tid):
        return dict(super().check(base, token, tool, tid), usd=0 if tool == 'museapp' else .5)


class Script:
    """按顺序给出复核结果；Exception 就抛出。"""
    def __init__(self, *seq): self.seq = list(seq); self.calls = 0
    def __call__(self, *a, **k):
        self.calls += 1; x = self.seq.pop(0) if self.seq else R_OK
        if isinstance(x, Exception):
            raise x
        return copy.deepcopy(x)


def run(tool, *reviews):
    db, blob, vid, ai = LocalDB(':memory:'), RT.FakeBlob(), Video(), FakeCompassAI()
    get = lambda u: blob.files[u] if u in blob.files else sample_mp4(5, False)
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=get, submit=vid.submit, check=vid.check, muse=vid,
                      poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    rv = Script(*reviews); w.planner.review = rv
    w.pipe.scout = None   # 先拍难段另有测试；这里只看出片后的复核
    j = new_plan_job({'prompt': '鸭川散步', 'images': [RT.jpeg_url(c) for c in ('red', 'green', 'blue')], 'duration': 10}, db, blob)
    RT.drain(w); confirm(db, j['id'], {'tools': [tool], 'resolution': '720p' if tool == 'museapp' else '1080p'}); RT.drain(w)
    return db, vid, w, rv, read_job(db, j['id'])


db, vid, w, rv, j = run('kling', R_HIGH)
t = j['tasks'][0]
check('付费工具有严重问题：整单 needs_fix，这条成片标待处理，视频照样能看', j['status'] == 'needs_fix' and t['qc'] == 'needs_fix' and t['status'] == 'done' and t.get('video'), f"{j['status']} {t.get('qc')} {t.get('error')}")
check('付费工具不自动重做：只复核一次，没有多提交', rv.calls == 1 and len(vid.full) == len(t['segs']) and not any(len(s.get('takes') or []) > 1 for s in t['segs']), f'{rv.calls} {len(vid.full)}')
n0 = len(vid.full)
RT.R(db, j['id'], op='redo', segs=[0], mode='kling', issues=[0]); RT.drain(w); j = read_job(db, j['id'])
check('用户按问题重做、复核没问题了：整单完成', j['status'] == 'done' and j['tasks'][0]['qc'] == 'ok' and len(vid.full) == n0 + 1 and rv.calls == 2, f"{j['status']} {j['tasks'][0].get('qc')}")

_, _, _, rv, j = run('kling', R_LOW)
check('只有轻微问题：完成', j['status'] == 'done' and j['tasks'][0]['qc'] == 'ok', j['status'])
_, _, _, rv, j = run('kling', RuntimeError('AI 账号满了'))
check('复核没做成：标「未复核」，但不拦着（完成）', j['status'] == 'done' and j['tasks'][0]['qc'] == 'unreviewed' and j['tasks'][0]['review'].get('error'), j['status'])

db, vid, w, rv, j = run('museapp', R_HIGH, R_OK)
t = j['tasks'][0]; n0 = len(vid.full)
check('Muse 我的账号：有严重问题也不自动重做，先给用户看第一版（Shuning 2027-01-02）',
      j['status'] == 'needs_fix' and t['qc'] == 'needs_fix' and t.get('video') and rv.calls == 1 and n0 == len(t['segs']) and not any(len(s.get('takes') or []) > 1 for s in t['segs']), f"{j['status']} {rv.calls} {n0}")
q = RT.R(db, j['id'], op='quote', segs=[0], mode='museapp', issues=[0])
check('重做前写明要用几段 Muse 额度', q['muse'] == 1 and '额度' in q['notes'][0] and '1 段' in q['notes'][0], q)
RT.R(db, j['id'], op='redo', segs=[0], mode='museapp', issues=[0]); RT.drain(w); j = read_job(db, j['id']); t = j['tasks'][0]
check('用户选了第 1 段：只重做这一段，拼好再检查', j['status'] == 'done' and len(vid.full) == n0 + 1 and rv.calls == 2 and t['segs'][0]['pick'] == 1 and len(t['segs'][1].get('takes') or []) <= 1, f"{j['status']} {len(vid.full) - n0}")

# 几段一起重做：Muse 的段互不相干，先全部交出去再等
orig = vid.check; seen = []
vid_busy = lambda base, token, tool, tid: (seen.append(len(vid.full)), orig(base, token, tool, tid))[1]
w.check = vid_busy; n1 = len(vid.full); RT.R(db, j['id'], op='redo', segs=[0, 1], mode='museapp', note='慢一点'); RT.drain(w); w.check = orig; j = read_job(db, j['id'])
check('两段一起重做：第一次查进度时两段都已经交出去', seen and seen[0] == n1 + 2 and all(s['pick'] for s in j['tasks'][0]['segs'][:2]), seen[:3])

# Mac 程序中途重启 / 出错
t = j['tasks'][0]; t['review'] = copy.deepcopy(R_HIGH); t['qc'] = 'needs_fix'; jid = j['id']
def reset(status, **k):
    x = copy.deepcopy(t); x.update(k); db.q('UPDATE MyVideoJob SET status=?, tasks=?, error=NULL WHERE id=?', [status, json.dumps([x]), jid])
reset('redoing', review_due=True); rv.seq = [R_OK]; c0 = rv.calls; n0 = len(vid.full)
w.start(jid, 'redo'); RT.drain(w); j = read_job(db, jid)
check('拼好新成片、还没复核完就重启：先补复核再定结局，不再提交', j['status'] == 'done' and rv.calls == c0 + 1 and len(vid.full) == n0 and not j['tasks'][0].get('review_due'), f"{j['status']} {rv.calls - c0} {len(vid.full) - n0}")
reset('redoing'); load = w.load
def noload(i): raise RuntimeError('断网')
w.load = noload; w.start(jid, 'redo'); RT.drain(w); w.load = load
check('重做时连任务都读不到：待处理的不会被写成完成', read_job(db, jid)['status'] == 'needs_fix', read_job(db, jid)['status'])

# ======================= 5 动画试拍 =======================
def anime_task(tool, usd):
    return dict(tool=tool, name=tool, n=1, anime=True, status='queued', resolution='720p', ratio='16:9', usd_est=usd, duration=15,
                segs=[dict(i=i, duration=5, first=i, last=None, status='queued', beat=b, prompt_en='SCENE\n' + 'A boy waves at the window and smiles. ' * 4)
                      for i, b in enumerate(('小明站着', '小明转身，然后跳起，接着挥手，随后大笑', '阿花摇尾巴'))])
check('动画 + 免费工具：不看金额，也先拍最难的一镜', scout_pick(anime_task('museapp', 0)) == 1)
check('动画 + 付费：剩下的不到 $1 不先试；够 $1 先试', scout_pick(anime_task('muse', .6)) is None and scout_pick(anime_task('kling', 3)) == 1)
two = anime_task('museapp', 0); two['segs'] = two['segs'][:2]
check('照片视频用我的 Muse：也先拍最难的一段；两段就试，一段不用试', scout_pick(dict(anime_task('museapp', 0), anime=False)) == 1 and scout_pick(dict(two, anime=False)) == 1 and scout_pick(dict(two, segs=two['segs'][:1])) is None)
check('付费模型两段：照旧不试', scout_pick(dict(two, tool='kling', usd_est=9)) is None)


class Cp:
    def __init__(self): self.calls = []
    def submit(self, base, token, task, prompt, ratio_req, images): self.calls.append((task['seg'], prompt)); return f'tid{len(self.calls)}', None, task['ratio']
    def check(self, base, token, tool, tid): return {'status': 'done', 'video_url': f'fake://{tid}', 'usd': 0}
    def get(self, url): return sample_mp4(2, False, '320x240')
td = Path(tempfile.mkdtemp())
def pipe(cp, scout, fix):
    return Pipeline(base='b', token='t', submit=cp.submit, check=cp.check, get=cp.get, outdir=td, cine=False, scout=scout, scout_fix=fix,
                    publish=lambda t, local, src: 'local://' + Path(local).name, log=lambda *a: None, check_s=0, sleep=lambda s: None)
import pipeline                                 # noqa: E402
pipeline.framed = lambda img, ratio, photo=None: img
IM = [b'\xff\xd8\xff\xd9'] * 3
fixed = []
def fix(job_id, t, s, issues):
    fixed.append(issues); s['prompt_en'] = 'FIXED ' + s['prompt_en']; return True
go = lambda cp, ts, scout, fx=fix: pipe(cp, scout, fx).run('A1', ts, 'x', '16:9', IM, save=lambda: None, audio=False, n_img=3)
cp = Cp(); ts = [anime_task('museapp', 0)]; go(cp, ts, lambda j, t, s: ['人物：脸变了']); t = ts[0]
check('试拍有严重问题：停下来问用户，不自己重拍；能看到这一段', [c[0] for c in cp.calls] == [1] and t['status'] == 'held' and t['scout']['state'] == 'ask' and t['scout']['url'] and not fixed and [s['status'] for s in t['segs']] == ['held', 'done', 'held'], t['scout'])
dbs = LocalDB(':memory:')
def answer(ts, **k):
    dbs.q("DELETE FROM MyVideoJob", []); dbs.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks) VALUES (?,?,?,?,?,?,?)', ['20270102-000000-aaaaaa', 1, 1, 'held', 'x', '{}', json.dumps(ts)])
    j = _redo.request(dbs, '20270102-000000-aaaaaa', dict(op='scout', n=0, **k), 30, read_job); return j['status'], j['tasks']
st, ts = answer(ts, go=True, again=True); check('用户选「改好再试一次」：排队', st == 'queued' and ts[0]['scout']['state'] == 'again', st)
go(cp, ts, lambda j, t, s: []); t = ts[0]
check('按问题改提示词、只重拍这一段，好了才拍其余的', [c[0] for c in cp.calls][:2] == [1, 1] and cp.calls[1][1].startswith('FIXED') and fixed == [['人物：脸变了']] and len(cp.calls) == 4 and t['status'] == 'done' and t['scout']['tries'] == 2, f'{[c[0] for c in cp.calls]} {t["status"]}')
cp = Cp(); ts = [anime_task('museapp', 0)]; go(cp, ts, lambda j, t, s: ['x']); _, ts = answer(ts, go=True, again=True); go(cp, ts, lambda j, t, s: ['x'], lambda *a: False)
check('改文字没用：不重拍，写明原因，继续等用户', len(cp.calls) == 1 and ts[0]['status'] == 'held' and ts[0]['scout']['state'] == 'ask' and '没有用额度' in ts[0]['scout']['note'], ts[0]['scout'])
_, ts = answer(ts, go=True); go(cp, ts, lambda j, t, s: ['x']); check('照样拍完', len(cp.calls) == 3 and ts[0]['status'] == 'done', ts[0]['status'])
fixed.clear(); cp = Cp(); ts = [anime_task('kling', 3)]; go(cp, ts, lambda j, t, s: ['x']); check('付费模型不给「再试一次」', raises(lambda: answer(ts, go=True, again=True), ValueError, '付费'))
cp = Cp(); ts = [anime_task('kling', 3)]; fixed.clear()
pipe(cp, lambda j, t, s: ['人物：脸变了'], fix).run('A3', ts, 'x', '16:9', IM, save=lambda: None, audio=False, n_img=3)
check('付费工具试拍有严重问题：不自动重拍，直接停下来问', [c[0] for c in cp.calls] == [1] and ts[0]['status'] == 'held' and not fixed)
an = (ROOT / 'anime.html').read_text(encoding='utf-8')
check('动画页认识「等你决定」和「待处理」', all(x in an for x in ("held:'等你决定'", "needs_fix:'待处理'", "op:'scout'")))

# ======================= 6 页面 =======================
check('动画页：结论标签、问题清单（段、时间、描述、建议）、勾选后按问题重做、每段报价', all(x in an for x in
      ('data-aiss=', 'x.fix', "op:'quote'", "op:'redo'", 'AI 检查发现问题，待处理', '未复核', 'data-afix')))
check('动画页不用 sunshine 色', '#FFC24B' not in an.upper())
si = (ROOT / 'simple.html').read_text(encoding='utf-8')
check('照片视频页：待处理的提示、每段报价和按问题重做、列表标红',
      all(x in si for x in ("needs_fix:'待处理'", 'AI 检查发现问题，待处理', 'data-qcfix=', '未复核')))
check('照片视频页：待处理的动画也留在这页看（不跳回动画页）', "['done','needs_fix','redo_queued','redoing'].includes(j.status)" in si)

print('\n' + ('全部通过' if not fails else f'失败 {len(fails)}')); sys.exit(1 if fails else 0)

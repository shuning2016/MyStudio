"""照片里没有的主角（2027-01-02 双头鸟）：写分镜时认出来 → 定妆图 → 确认 → 画进每段用的照片 → 才能生成。假接口，不联网、不花钱。
运行：python3 tests/hero_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import worker, _hero, _core                        # noqa: E402
from _mvqueue import LocalDB                       # noqa: E402
from fakes import FakeCompassAI, FakeVideo, Resp   # noqa: E402
from media_fixture import sample_mp4               # noqa: E402
from planner import Planner, _size                 # noqa: E402
from _confirm import handle                        # noqa: E402
from _job import read_job                          # noqa: E402
from _jobs import handle_post                      # noqa: E402
from _plan import new_plan_job                     # noqa: E402
from pipeline import ffmpeg_bin                    # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')
def raises(fn, exc=ValueError):
    try: fn()
    except exc as e: return str(e) or 'x'
    return ''
def pic(color, size='600x800'):
    f = Path(tempfile.mkdtemp()) / 'a.jpg'
    subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s={size}', '-frames:v', '1', str(f)], check=True)
    return f.read_bytes()
URL = lambda b: 'data:image/jpeg;base64,' + base64.b64encode(b).decode()
PH = [pic(c) for c in ('red', 'green', 'blue')]; BIRD = pic('white', '800x800')


class AI(FakeCompassAI):
    """认得主角的假 AI：写分镜时报出双头鸟；站位；检查（problems 按顺序给）。"""
    def __init__(self, heroes=True):
        super().__init__(people=False); self.heroes = heroes; self.hide = (); self.problems = []; self.checks = 0
    def post(self, url, headers=None, json=None, timeout=None):
        text = '\n'.join(c.get('text', '') for c in ((json or {}).get('messages') or [{'content': []}])[0]['content'] if c.get('type') == 'text')
        say = lambda o: Resp(200, {'content': [{'type': 'text', 'text': __import__('json').dumps(o, ensure_ascii=False)}], 'stop_reason': 'end_turn', 'usage': {}})
        if '每张照片里主角在哪' in text:
            self.texts.append(text); ids = [int(x) for x in re.findall(r'^图片(\d+)：', text, re.M)]
            return say({'photos': [dict(i=i, show=i not in self.hide, place=f'left third, flying right ({i})') for i in ids]})
        if '【新图】' in text:
            self.checks += 1; return say({'problems': self.problems.pop(0) if self.problems else [], 'heads': [100, 100, 300, 250]})
        r = super().post(url, headers=headers, json=json, timeout=timeout)
        if '"heroes"' in text and self.heroes:
            o = r._o['content'][1]['text']; d = __import__('json').loads(re.search(r'\{.*\}', o, re.S).group(0))
            d['heroes'] = [dict(name='双头鸟', look='一只白鸟，一个身子上并排长出两条脖子、两个头')]; return say(d)
        return r


def setup(heroes=True):
    class Blob:
        files = {}
        def put(self, p, data, ct, ttl_days=None):
            u = f'https://blob.test/{p}?n={len(self.files)}'; self.files[u] = data; return u
        def delete(self, urls):
            for u in urls: self.files.pop(u, None)
    class Vid(FakeVideo):
        def submit(self, base, token, task, prompt, ratio, images): self.imgs = getattr(self, 'imgs', []) + [images]; return super().submit(base, token, task, prompt, ratio, images)
    db, blob, vid, ai = LocalDB(':memory:'), Blob(), Vid(), AI(heroes); clip = sample_mp4(5, False)
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=lambda u: blob.files[u] if u in blob.files else clip,
                      submit=vid.submit, check=vid.check, poll_s=0, check_s=0, log=lambda *a: None, retry_s=0, muse=vid,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    w.planner.review = lambda *a, **k: dict(verdict='good', summary='', issues=[])
    w.draws = []; w.fail = []
    def image(parts, ratio, owner=None):
        if w.fail: raise w.fail.pop(0)
        w.draws.append((parts[0]['text'], ratio, [base64.b64decode(p['inlineData']['data']) for p in parts if 'inlineData' in p])); return BIRD, .07
    w.anime._image = image
    return db, blob, vid, ai, w
def drain(w):
    w.tick(); end = time.time() + 600
    while w.active and time.time() < end: time.sleep(.02)
def plan(db, blob, w, **k):
    j = new_plan_job({'prompt': '30秒，双头鸟从第一幅图起飞，飞过第二幅，落在第三幅', 'images': [URL(b) for b in PH], 'duration': 15, 'tools': ['museapp'], 'sound': 'silent', **k}, db, blob); drain(w); return j['id']
CH = {'tools': ['museapp'], 'sound': 'silent'}

# ---------- 1 认出来、拦住 ----------
db, blob, vid, ai, w = setup(); jid = plan(db, blob, w); act = lambda **k: handle(db, dict(id=jid, op='hero', choice=CH, **k)); job = lambda: read_job(db, jid)
H = lambda: job()['params']['storyboard']['hero']
check('写分镜时认出照片里没有的主角', [x['name'] for x in H()['list']] == ['双头鸟'] and not H()['off'], H())
q = handle(db, dict(id=jid, op='quote', choice=CH))
check('报价带上「还差什么」：先定妆图，要画进 3 张照片', q['hero']['stage'] == 'sheet' and q['hero']['need'] == [0, 1, 2], q['hero'])
check('没定样子就不能生成（服务器也拦）', '定妆图' in raises(lambda: handle(db, dict(id=jid, op='confirm', choice=CH))) and job()['status'] == 'planned')
check('还没画就说「就用这个样子」：不行', raises(lambda: act(act='ok', i=0)) and job()['status'] == 'planned')

# ---------- 2 定妆图 ----------
j = act(act='sheet', i=0, look='一只金鸟，两个头', choice_=1) if False else handle(db, dict(id=jid, op='hero', choice=dict(CH, beats={'0-None': '我改过的第一段'}), act='sheet', i=0, look='一只金鸟，两个头'))
check('排队给 Mac，页面上改过的分镜文字一起存下', j['status'] == 'draw_queued' and j['params']['storyboard']['beats']['0-None'] == '我改过的第一段', j['status'])
drain(w); h = H()
check('画好一版、回到分镜；用的是用户改过的长相，照着照片的画风', job()['status'] == 'planned' and len(h['list'][0]['v']) == 1 and '两个头' in w.draws[0][0] and len(w.draws[0][2]) == 2 and not h.get('want') and not h['list'][0]['ok'], h)
act(act='sheet', i=0, note='脖子再长一点'); drain(w)
check('按意见重画：带上一版和意见', '脖子再长一点' in w.draws[1][0] and len(w.draws[1][2]) == 3 and H()['list'][0]['pick'] == 1)
act(act='pick', i=0, v=0); check('可以换回第 1 版', H()['list'][0]['pick'] == 0 and job()['status'] == 'planned')
from planner import PlanError
w.fail = [PlanError('连不上 Compass')]; act(act='sheet', i=0); drain(w)
check('没画成：回到分镜，写明原因，原来的图还在', job()['status'] == 'planned' and '连不上' in H()['error'] and len(H()['list'][0]['v']) == 2)

# ---------- 3 画进照片 ----------
ai.hide = (2,); ai.problems = [['只有一个头']]; n = len(w.draws); act(act='ok', i=0); check('确认后自动接着画进照片', job()['status'] == 'draw_queued'); drain(w); h = H(); q = handle(db, dict(id=jid, op='quote', choice=CH))
check('主角不出现的那张不画、用原照片', h['frames']['1'].get('skip') and q['hero']['stage'] == 'ready', (h['frames'].get('1'), q['hero']))
check('有硬伤的自动重画一次、用好的那张', len(w.draws) - n == 3 and sorted(len(h['frames'][k]['v']) for k in ('0', '2')) == [1, 2] and not any(_hero.cur(h['frames'][k]).get('problems') for k in ('0', '2')), h['frames'])
v = _hero.cur(h['frames']['0'])
check('画好的图和原照片同一个画幅', abs(_size(Path(v['local']).read_bytes())[0] / _size(Path(v['local']).read_bytes())[1] - .75) < .01, _size(Path(v['local']).read_bytes()))
ps = _hero.photos_of(job()['params']['storyboard'])
check('说明里写上主角已经在图里；没画的那张不写', '双头鸟' in ps[0]['caption'] and '双头鸟' not in ps[1]['caption'])
before = json.dumps(H()['frames']['2']); act(act='frame', k=0, note='大一点'); drain(w)
check('只重画一张，别的不动', '大一点' in w.draws[-1][0] and len(H()['frames']['0']['v']) >= 2 and json.dumps(H()['frames']['2']) == before and job()['status'] == 'planned')
act(act='frame_pick', k=0, v=0); check('单张也能换回旧版', H()['frames']['0']['pick'] == 0)
from heroes import Heroes
f = dict(v=[]); hh = Heroes(None, lambda *a: (BIRD, .07), lambda p: str(p), log=lambda *a: None)
seq = iter([(['只有一个头'], [1, 1, 2, 2]), (['没画出鸟'], None)]); hh._check = lambda *a: next(seq)
hh._one(dict(id='x', owner=None), job()['params']['storyboard'], 0, dict(f, place='left'), PH[0], '', Path(tempfile.mkdtemp())) if False else None
ff = dict(v=[], place='left'); hh._one(dict(id='x', owner=None), job()['params']['storyboard'], 0, ff, PH[0], '', Path(tempfile.mkdtemp()))
check('两次都有问题：用画出了主角的那张，不用没画出来的', ff['pick'] == 0 and len(ff['v']) == 2, ff)
check('定妆图只发给 _image，没碰视频', not vid.calls)

# ---------- 4 生成：交给视频模型的是画了主角的图 ----------
handle(db, dict(id=jid, op='confirm', choice=CH)); drain(w); j = job(); t = j['tasks'][0]
first = {c['seg']: im[0] for c, im in zip(vid.calls, vid.imgs)}; white = lambda b: sum(subprocess.run([ffmpeg_bin(), '-v', 'error', '-i', '-', '-vf', 'scale=1:1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], input=b, capture_output=True).stdout) > 700
check('第 1、3 段开头是画了主角的图，第 2 段是原照片', white(first[0]) and white(first[2]) and not white(first[1]) and j['status'] == 'done', (j['status'], t.get('error'), {k: len(v) for k, v in first.items()}))
check('导演提示词知道主角已经在图里', any('Segments to write' in x and '已经画在这张图里' in x for x in ai.texts))
check('以后重做用的照片也是画了主角的', white((Path(w.out) / f'{jid}_photo1.jpg').read_bytes()))

# ---------- 5 不画 / 跳过分镜 / 没有主角 / 停止 / 改想法 ----------
db, blob, vid, ai, w = setup(); jid = plan(db, blob, w); act(act='off', off=True)
check('选「不用画」：可以直接生成', handle(db, dict(id=jid, op='quote', choice=CH))['hero']['stage'] == 'off'); handle(db, dict(id=jid, op='confirm', choice=CH)); drain(w); check('照文字拍完', job()['status'] == 'done', job()['error'])
jid = plan(db, blob, w, auto=True); j = job()
check('跳过分镜但缺主角：停下来说明，不去花额度', j['status'] == 'planned' and '双头鸟' in j['error'] and not j['tasks'] and len(j['params'].get('photo_previews') or []) == 3, (j['status'], j['error']))
act(act='sheet', i=0); j = handle_post(db, dict(op='stop', id=jid)); check('画的时候停止：回到分镜', j['status'] == 'planned' and not j['params']['storyboard']['hero'].get('want'), j['status'])
act(act='sheet', i=0); drain(w); act(act='ok', i=0); drain(w); n = len(w.draws)
handle(db, dict(id=jid, op='rewrite', choice=dict(CH, prompt='双头鸟先喝水再飞'))); drain(w); h = H()
check('想法改了重写分镜：定妆图留着，站位按新情节重画', h['list'][0]['ok'] and len(h['list'][0]['v']) == 1 and h['frames'] == {} and handle(db, dict(id=jid, op='quote', choice=CH))['hero']['stage'] == 'frames', h)
act(act='frames'); drain(w); check('一键补画', len(w.draws) == n + 3 and handle(db, dict(id=jid, op='quote', choice=CH))['hero']['stage'] == 'ready')
Path(_hero.cur(H()['frames']['0'])['local']).unlink(); handle(db, dict(id=jid, op='confirm', choice=CH)); c0 = len(vid.calls); drain(w)
check('画好的图不见了：报错，不会悄悄用没有主角的照片去拍', job()['status'] == 'failed' and len(vid.calls) == c0 and '不在 Mac' in (job()['error'] or ''), (job()['status'], job()['error']))
db, blob, vid, ai, w = setup(False); jid = plan(db, blob, w)
check('照片里都有：和以前一样，直接能生成', handle(db, dict(id=jid, op='quote', choice=CH))['hero']['stage'] == 'none'); handle(db, dict(id=jid, op='confirm', choice=CH)); drain(w); check('（拍完）', job()['status'] == 'done')
# 接力的模型（可灵）：同一张照片既是上一段结尾又是下一段开头，只画一次
p = _core.resolve_plan(dict(duration=10, n_images=3, tools=['kling'], storyboard=dict(photos=[{}] * 3, tool='kling', beats={}, hero=dict(list=[dict(name='x', look='y', v=[], pick=None, ok=False)], frames={}, off=False))))
check('首尾帧接力：3 张照片各画一次', p['hero']['need'] == [0, 1, 2])
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

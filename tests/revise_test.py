"""按问题改提示词 + 裁照片不切人 + 复核依据 + 意见送到对的段。假 Compass + ffmpeg 真视频，不花钱。
运行：python3 tests/revise_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
from _mvqueue import LocalDB                  # noqa: E402
from _plan import new_plan_job                 # noqa: E402
from _confirm import confirm                   # noqa: E402
from _job import read_job                      # noqa: E402
import worker, _redo, _core, _compass, _framing, skillbook   # noqa: E402
from planner import Planner                   # noqa: E402
from pipeline import ffmpeg_bin, frames_every, probe   # noqa: E402
from media_fixture import sample_mp4          # noqa: E402
from fakes import FakeCompassAI, FakeVideo    # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')

# ---------- 1 裁照片不切人（冰激凌那条的真实位置） ----------
H = lambda *b: [round(x * 1000) for x in b]
TALL = dict(heads=[H(.27, .37, .46, .53), H(.37, .49, .55, .68), H(.71, .48, .89, .66)], main=H(0, .37, 1, .9))
WIDE = dict(heads=[H(.18, .56, .3, .75), H(.32, .48, .45, .7), H(.53, .39, .65, .6), H(.78, .33, .92, .55)], main=H(.1, .33, 1, 1))
p1, p2 = _framing.clean(json.loads(json.dumps(TALL)), (1200, 1600)), _framing.clean(json.loads(json.dumps(WIDE)), (1600, 1200))
check('竖 + 横两张：自动选 4:3，并说明 3:4 会切掉谁', _framing.choose([p1, p2])[0] == '4:3' and '照片 2 里的 2 个人' in _framing.choose([p1, p2])[1])
check('Veo 只有横竖两种：选 16:9', _framing.choose([p1, p2], ['16:9', '9:16'])[0] == '16:9')
w = _framing.window(p1, 4 / 3); check('竖图裁成横的：三个头都在', all(b[1] >= w[1] and b[3] <= w[3] for b in p1['heads']), w)
side = dict(w=1600, h=900, heads=[[.8, .2, .95, .5]], main=None); w = _framing.window(side, 3 / 4)
check('人站在最右边：裁的窗口跟过去，不再居中', w[0] < .8 and w[2] > .95 and _framing.loss(side, 3 / 4)['cut'] == 0, w)
check('没有位置信息：不报警、不选比例，照旧居中', _framing.choose([dict(caption='x')]) == (None, '') and _framing.cuts([{}], '3:4') == '')
check('位置乱写（反的、出界、不是数字）被丢掉', _framing.clean(dict(heads=[[900, 0, 100, 5], ['a', 1, 2, 3], None, [-50, 0, 2000, 500]], main='x'))['heads'] == [[0.0, 0.0, 1.0, .5]] and _framing.box([[0, 100, 500, 900]]) == [0.0, .1, .5, .9])
for photos, want in (([p1, p2], '4:3'), ([p1, p1], 'adaptive'), ([p2, p2], 'adaptive')):
    x = _core.plan(dict(tools=['kling'], resolution='480p', duration=5, ratio='adaptive', image_count=2, photos=photos))[0]
    check(f'单段两张图：比例定为 {want}', x['ratio'] == want, (x['ratio'], x['notes']))
x = _core.plan(dict(tools=['kling'], resolution='480p', duration=5, ratio='3:4', image_count=2, photos=[p1, p2]))[0]
check('自己选了会切人的 3:4：尊重选择，但提醒并建议 4:3', x['ratio'] == '3:4' and any('会切掉照片 2' in n and '4:3' in n for n in x['notes']), x['notes'])
far = dict(w=3000, h=1000, heads=[[0, .4, .05, .6], [.95, .4, 1, .6]], main=None)
x = _core.plan(dict(tools=['kling'], resolution='480p', duration=5, ratio='adaptive', image_count=2, photos=[p1, far]))[0]
check('怎么裁都会切人：说清楚，建议换照片', any('没有一种比例' in n for n in x['notes']), x['notes'])


def jpeg(vf, size):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=black:s={size}', '-vf', vf, '-frames:v', '1', str(f)], check=True)
        return f.read_bytes()
def gray(data, vf='null'):
    o = subprocess.run([ffmpeg_bin(), '-v', 'error', '-i', '-', '-vf', vf + ',scale=16:16,format=gray', '-f', 'rawvideo', '-'], input=data, capture_output=True).stdout
    return sum(o) / len(o)
right = jpeg('drawbox=x=1300:y=300:w=200:h=200:c=white:t=fill', '1600x900')     # 白块 = 站在右边的人
info = dict(heads=[[.8, .3, .95, .58]], main=None, w=1600, h=900)
a, b = _compass.crop_to(right, 3 / 4), _compass.crop_to(right, 3 / 4, info)
check('真的裁图：居中会把右边的人裁没，带位置就留住', gray(a) < 3 and gray(b) > 12 and _compass.image_size(b) == (675, 900), (gray(a), gray(b)))

# ---------- 2 补丁检查 ----------
OLD = ('SCENE CONTEXT\nfirst-frame image and last-frame image.\n\nACTION\n0-2s: they walk. 2-4s: the mother looks at the cone.\n\nCAMERA\nSlow push-in at 2 km/h.\n' + 'Same people. ' * 5)
seg = dict(duration=5, first=0, last=1, has_prev=False, has_next=False)
ISS = [dict(who='ai', at=3, desc='没咬到', fix='咬一口'), dict(who='user', at=None, desc='爸爸不见了'), dict(who='ai', at=1, desc='发型不对')]
T = lambda n, c, **k: dict(issue=n, cause=c, why='第 3 秒', todo=k.get('todo', ''))
E1 = dict(issue=1, find='the mother looks at the cone.', replace='the mother bites the cone held by the older girl.', zh='看 → 咬')
good = dict(triage=[T(1, 'prompt'), T(2, 'image', todo='换成横屏'), T(3, 'not_real')], edits=[E1])
C = lambda d, iss=ISS: skillbook.check_revision(OLD, d, iss, seg, 'kling')
new, tri, _, bad = C(good)
check('合格的补丁：只换了那一句，其余一字不动', not bad and new == OLD.replace(E1['find'], E1['replace']) and tri[0]['edits'][0]['zh'] == '看 → 咬' and tri[1]['todo'] == '换成横屏', bad)
def has(d, word, iss=ISS): return any(word in x for x in C(d, iss)[3])
check('漏了一条问题 → 退回', has(dict(good, triage=good['triage'][:2]), 'issue 3: missing'))
check('说是提示词的问题却没改 → 退回', has(dict(good, edits=[]), 'no edit fixes it'))
check('用户写的问题不许判成“没这回事”', has(dict(good, triage=[T(1, 'prompt'), T(2, 'not_real'), T(3, 'not_real')]), 'written by the user'))
check('原句对不上 / 出现两次 → 退回', has(dict(good, edits=[dict(E1, find='nothing like this')]), 'occurs 0 times') and has(dict(good, edits=[dict(E1, find='Same people.')]), 'occurs 5 times'))
check('判成误报还去改 → 退回', has(dict(good, edits=[E1, dict(E1, issue=3, find='they walk.', replace='they run.')]), 'judged not_real'))
check('没写依据 / 没说怎么换图 → 退回', has(dict(good, triage=[dict(T(1, 'prompt'), why=''), T(2, 'image'), T(3, 'not_real')]), '"why"') and has(dict(good, triage=[T(1, 'prompt'), T(2, 'image'), T(3, 'not_real')]), '"todo"'))
check('新句子带否定、超字数 → 退回', has(dict(good, edits=[dict(E1, replace='the mother does not look.')]), 'negative') and has(dict(good, edits=[dict(E1, replace='x' * 2600)]), 'limit'))
check('格式乱七八糟也不崩', C(dict(triage=['x', None, {'issue': 'a'}], edits=[None, 3, {'issue': None}]))[3])

# ---------- 3 意见送到对的段 ----------
t3 = dict(segs=[{}, {}, {}]); ph4 = [{}] * 4
r = _redo.route(t3, '第三幕大势至菩萨手上的佛珠太大了\n几个场景转场不自然', 0, ph4)
check('真实例子：第三幕 → 第 3 段；转场 → 每一段', [x['segs'] for x in r] == [[2], [0, 1, 2]] and all(x['why'] for x in r), r)
G = lambda d, seg=0, **k: [x['segs'] for x in _redo.route(t3, d, seg, ph4, **k)]
check('没写第几幕：留在选的那段；「第 4.5 秒」不当成第几段', G('爸爸不见了', 1) == [[1]] and G('第 4.5 秒手变形', 1) == [[1]])
check('第 2 张照片、第二个镜头、第4幅图', G('第 2 张照片里的人不见了') == [[1]] and G('第二个镜头太快') == [[1]] and G('第4幅图没出现') == [[2]])
check('指明了秒数的「转场」只算这一段', G('转场有残影', 1, at=3.0) == [[1]])
check('超出范围的不乱猜', G('第九幕太暗', 1) == [[1]])


# ---------- 4 整条走一遍 ----------
class Blob:
    def __init__(self): self.files = {}
    def put(self, pathname, data, ct, ttl_days=None):
        u = f'https://blob.test/{pathname}?n={len(self.files)}'; self.files[u] = data; return u
    def delete(self, urls): [self.files.pop(u, None) for u in urls]
class Video(FakeVideo):
    def __init__(self): super().__init__(); self.full = []
    def submit(self, base, token, task, prompt, ratio, images):
        self.full.append(dict(task=task, prompt=prompt, ratio=ratio, images=images)); return super().submit(base, token, task, prompt, ratio, images)
def drain(w):
    w.tick(); end = time.time() + 120
    while w.active and time.time() < end: time.sleep(.02)
uri = lambda b: 'data:image/jpeg;base64,' + base64.b64encode(b).decode()
tall, wide = jpeg('drawbox=x=300:y=600:w=600:h=300:c=gray:t=fill', '1200x1600'), jpeg('drawbox=x=1250:y=400:w=220:h=260:c=white:t=fill', '1600x1200')
def job(where, pics, dur, size, **k):
    db, blob, vid, ai = LocalDB(':memory:'), Blob(), Video(), FakeCompassAI(); ai.where = where
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=lambda u: blob.files[u] if u in blob.files else sample_mp4(5, False, size()),
                      submit=vid.submit, check=vid.check, poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    j = new_plan_job(dict({'prompt': '一起吃冰激凌', 'images': [uri(x) for x in pics], 'duration': dur, 'tools': ['kling'], 'sound': 'silent'}, **k), db, blob)
    drain(w); confirm(db, j['id'], {}); drain(w); return db, vid, ai, w, read_job(db, j['id'])
R = lambda db, jid, **k: _redo.request(db, jid, dict(id=jid, n=0, **k), 30, read_job)

size = ['480x360']
db, vid, ai, w, j = job([TALL, WIDE], [tall, wide], 5, lambda: size[0]); sub = vid.full[0]; dim = [_compass.image_size(x) for x in sub['images']]
check('新视频：两张图都裁成 4:3 再提交', j['status'] == 'done' and j['tasks'][0]['ratio'] == '4:3' and all(abs(a / b - 4 / 3) < .02 for a, b in dim), (j['status'], j['tasks'][0].get('error'), dim))
rv = j['tasks'][0]['review']
check('复核：5 秒看 20 帧，带上 2 张原照片', rv.get('frames') == 20 and rv.get('photos') == 2, rv)

# 旧任务：竖版切掉人、没有位置信息（和真实那条一样）
size[0] = '360x480'
db, vid, ai, w, j = job(None, [tall, wide], 5, lambda: size[0], ratio='3:4'); jid = j['id']
for p in j['params']['storyboard']['photos']:
    for k in ('w', 'h', 'heads', 'main'): p.pop(k, None)
t = j['tasks'][0]; t['review'] = dict(verdict='redo', summary='', frames=20, photos=2, issues=[
    dict(seg=1, t=4.5, severity='high', type='人物', desc='爸爸被切掉', fix='镜头拉远'), dict(seg=1, t=3.5, severity='high', type='剧情', desc='没咬到', fix='咬一口')])
db.q('UPDATE MyVideoJob SET params=?, tasks=? WHERE id=?', [json.dumps(j['params']), json.dumps(t and j['tasks']), jid])
ai.where = [TALL, WIDE]; n0 = len(vid.full); old = t['segs'][0]['prompt_en']
def reply(old, n, text):
    f = 'They walk forward together;'
    return dict(triage=[dict(issue=1, cause='image', why='末帧被裁', todo='换成横屏就都在了'), dict(issue=2, cause='prompt', why='3.0 秒只是看着', todo='')],
                edits=[dict(issue=2, find=f, replace='The older girl lifts her cone and the mother bites it;', zh='只写了走路 → 写明妈妈咬一口')])
ai.revise = reply
R(db, jid, op='prompts', segs=[0], mode='kling', issues=[0, 1]); drain(w); fx = read_job(db, jid)['tasks'][0]['fix']; it = fx['items'][0]
check('旧任务重做：认出会切人，画幅换成 4:3 并说明', fx['status'] == 'ready' and fx['ratio'] == '4:3' and fx['ratio_changed'] and '照片 2' in fx['ratio_note'], fx)
check('每条问题都有判断；只改了一句，其余一字不动', [x['cause'] for x in it['triage']] == ['image', 'prompt'] and it['prompt'] == old.replace('They walk forward together;', 'The older girl lifts her cone and the mother bites it;') and it['missed'] == [], it)
req = next(b for b in reversed(ai.bodies) if '<old_prompt>' in str(b)); txt = ai.texts[-1]
n_img = sum(c['type'] == 'image' for c in req['messages'][0]['content'])
check('改写的 AI 看得到：裁好的首尾帧 2 张 + 原照片 2 张 + 有问题的视频 20 帧', n_img == 24 and '[flawed video, 3.38s]' in txt and 'uncropped' in txt, n_img)
check('发给它的是专门的修改 skill，不再塞整套写作 skill', 'mystudio-prompt-revision' in txt and 'higgsfield' not in txt and len(txt) < 20000, len(txt))
check('写提示词时没有提交视频', len(vid.full) == n0)
size[0] = '480x360'; q = R(db, jid, op='quote', fix=True, segs=[0], mode='kling'); R(db, jid, op='redo_fix', prompts={}, expect=q['usd']); drain(w)
j = read_job(db, jid); t = j['tasks'][0]; sub = vid.full[-1]
check('重做：提交的两张图是 4:3，成片也变成横屏', len(vid.full) == n0 + 1 and all(abs(a / b - 4 / 3) < .02 for a, b in map(_compass.image_size, sub['images'])) and sub['ratio'] == '4:3' and t['ratio'] == '4:3'
      and probe(t['local'])['w'] > probe(t['local'])['h'], (t['ratio'], t['segs'][0]['takes'][-1].get('error')))
check('重做后的复核也带原照片', t['review'].get('photos') == 2 and t['round'] == 2, t['review'])

# 全是改文字没用的问题 → 直接重做也不提交
ai.revise = lambda o, n, x: dict(triage=[dict(issue=i + 1, cause='not_real', why='1.1 秒能看到其实咬到了', todo='') for i in range(n)], edits=[])
t['review']['issues'] = [dict(seg=1, t=3.5, severity='high', type='剧情', desc='没咬到', fix='咬')]; db.q('UPDATE MyVideoJob SET tasks=? WHERE id=?', [json.dumps(j['tasks']), jid]); n0 = len(vid.full)
R(db, jid, op='redo', segs=[0], mode='kling', issues=[0]); drain(w); tk = read_job(db, jid)['tasks'][0]['segs'][0]['takes'][-1]
check('选中的都是误报：不提交、不花视频钱，并说明', len(vid.full) == n0 and tk['status'] == 'failed' and '没有用' in tk['error'] and '咬到了' in tk['error'], tk)
# 一直不合格：返工两次后停下，不提交
calls = []
ai.revise = lambda o, n, x: (calls.append(x), dict(triage=[], edits=[]))[1]
R(db, jid, op='prompts', segs=[0], mode='kling', issues=[0]); drain(w); fx = read_job(db, jid)['tasks'][0]['fix']
check('一直不合格：带着原因返工 2 次，仍不行就说没写成', fx['status'] == 'failed' and len(calls) == 3 and 'rejected by the checker' in calls[1] and '没有提交视频' in fx['error'], fx)
R(db, jid, op='drop_fix')

# 多段只换一段：画幅不动，只提醒
size[0] = '360x480'; tall2 = jpeg('null', '1200x1600')
db, vid, ai, w, j = job(None, [tall, wide, tall2], 10, lambda: size[0], ratio='3:4'); jid = j['id']; photos = j['params']['storyboard']['photos']
for p, x in zip(photos, (TALL, WIDE, dict(heads=[], main=None))): p.update(json.loads(json.dumps(x)))
for p, s in zip(photos, ((1200, 1600), (1600, 1200), (1200, 1600))): _framing.clean(p, s)
db.q('UPDATE MyVideoJob SET params=? WHERE id=?', [json.dumps(j['params']), jid])
R(db, jid, op='prompts', segs=[0], mode='kling', note='慢一点'); drain(w); fx = read_job(db, jid)['tasks'][0]['fix']
check('两段的视频只换一段：保持 3:4，提醒要整条一起换', fx['ratio'] == '3:4' and not fx['ratio_changed'] and '整条一起换' in fx['ratio_note'], fx)
R(db, jid, op='drop_fix'); n0 = len(vid.full); size[0] = '480x360'
R(db, jid, op='redo', segs=[0, 1], mode='kling', note='慢一点'); drain(w); t = read_job(db, jid)['tasks'][0]; sub = vid.full[n0:]
check('两段一起重做：都换成 4:3，接缝两边接得上', len(sub) == 2 and all(abs(a / b - 4 / 3) < .02 for s in sub for a, b in map(_compass.image_size, s['images'])) and t['ratio'] == '4:3', [[_compass.image_size(x) for x in s['images']] for s in sub])
R(db, jid, op='issue_add', seg=0, parts=[dict(seg=1, desc='佛珠太大', at=None), dict(seg=0, desc='转场不自然'), dict(seg=1, desc='转场不自然')])
check('确认后的意见各记到各的段', [(x['seg'], x['desc']) for x in read_job(db, jid)['tasks'][0]['my_issues']] == [(1, '佛珠太大'), (0, '转场不自然'), (1, '转场不自然')])

# ---------- 5 复核：指不出帧的不收 ----------
pl = Planner('b', 't', claude_key='personal', log=lambda *a: None); f = Path(tempfile.mkdtemp()) / 'v.mp4'; f.write_bytes(sample_mp4(5, False)); seen = []
iss = lambda fr, d: dict(seg=1, t=3.5, frames=fr, severity='high', type='剧情', desc=d, fix='x')
pl.chat = lambda c, **k: (seen.append(c), json.dumps(dict(verdict='redo', summary='s', issues=[iss([3.38, 3.62], '真'), iss([], '没依据'), iss([9.9], '帧不存在'), iss('x', '乱写')])))[1]
r = pl.review(f, '想法', {}, [dict(duration=5, beat='b', local=str(f))], [tall])
check('只收指得出帧的问题，并记下是哪几帧', [x['desc'] for x in r['issues']] == ['真'] and r['issues'][0]['frames'] == [3.38, 3.62] and r['dropped'] == 3, r)
long = Path(tempfile.mkdtemp()) / 'l.mp4'; long.write_bytes(sample_mp4(40, False))
check('长片自动放稀，不超过 90 帧', 85 <= len(frames_every(long, 4, 320, 90)) <= 90, len(frames_every(long, 4, 320, 90)))
# 2026-12-20：抽帧标的秒数比真实画面早，接缝后的画面被标成接缝前，AI 因此报假的「闪回」。黑白相间的片子，标的秒数必须和颜色对得上
def _side(dur, cut):
    v = Path(tempfile.mkdtemp()) / 'bw.mp4'
    subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f"color=c=black:s=160x90:d={dur}:r=24,format=gray,geq=lum='if(mod(floor((T+.001)/{cut}),2),235,16)',format=yuv420p", '-c:v', 'libx264', str(v)], check=True)
    def white(b):
        return sum(subprocess.run([ffmpeg_bin(), '-v', 'error', '-f', 'mjpeg', '-i', '-', '-vf', 'scale=4:4,format=gray', '-f', 'rawvideo', '-'], input=b, capture_output=True).stdout) / 16 > 128
    return [t for t, b in frames_every(v, 4, 160, 90) if white(b) != bool(int((t + .006) / cut) % 2)]
check('抽帧标的秒数和画面对得上：短片、长片放稀都不跨剪辑点', _side(6, 1.5) == [] and _side(48, 4.25) == [], (_side(6, 1.5), _side(48, 4.25)))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

"""2026-12-20 三个不花钱的质量功能：片尾字卡、经验库、难的一段先拍。离线测试，ffmpeg 真视频 + 假模型接口。
运行：python3 tests/polish_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'api'), str(ROOT / 'tests')]
import _core, _lessons, _redo
from _mvqueue import LocalDB, LocalBlob
from pipeline import Pipeline, probe, ffmpeg_bin, scout_pick
from finishing import finish, endcard
from media_fixture import sample_mp4
from _job import read_job

fails = []
def check(name, ok, info=''):
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else f'  {info}')); ok or fails.append(name)

def raises(fn, exc, word=''):
    try:
        fn(); return False
    except exc as e:
        return word in str(e)

td = Path(tempfile.mkdtemp())

# ======================= ④ 片尾字卡 =======================
check('日期：同一天', _core.date_line(['2026-04-03', '2026-04-03']) == '2026年4月3日')
check('日期：同一月 / 跨月 / 跨年 / 没有', (_core.date_line(['2026-04-03', '2026-04-20']), _core.date_line(['2026-03-30', '2026-04-02']),
                                   _core.date_line(['2025-12-30', '2026-01-02']), _core.date_line(['', None])) == ('2026年4月', '2026年3–4月', '2025–2026', ''))
ON = {'endcard': True}
check('默认关', _core.endcard_of({'photo_dates': ['2026-04-03']}, {'title': '海边'}, {}) is None)
check('打开后片名用分镜标题、第二行是日期', _core.endcard_of({'photo_dates': ['2026-04-03']}, {'title': '海边'}, ON) == {'title': '海边', 'line': '2026年4月3日'})
check('页面上能改片名、能关掉', _core.endcard_of({}, {'title': 'x'}, dict(ON, endcard_title=' 我的 片 '))['title'] == '我的 片'
      and _core.endcard_of({}, {'title': 'x'}, {'endcard': False}) is None and _core.endcard_of({'endcard': False}, {'title': 'x'}, {}) is None)
check('没有片名就不打', _core.endcard_of({}, {'title': ''}, ON) is None)
params = dict(mode='storyboard', duration=20, tools=['kling'], n_images=3, resolution='1080p', ratio='adaptive', sound='silent', count=1,
              photo_dates=['2026-04-03', '', '2026-04-05'],
              storyboard=dict(title='冰激凌', tool='kling', photos=[{'i': k + 1} for k in range(3)], beats={'0-1': 'a', '1-2': 'b'}))
newp0, tasks0, _ = _core.confirm_plan(params, {})
check('没勾就确认：任务上没有字卡，参数记为关', 'endcard' not in tasks0[0] and newp0['endcard'] is False)
newp, tasks, _ = _core.confirm_plan(params, ON)
check('打开后再报价也记得是开的', _core.confirm_plan(newp, {})[1][0].get('endcard') == tasks[0].get('endcard') and bool(tasks[0].get('endcard')))
check('确认分镜：字卡跟到每条任务上，开关记在参数里', tasks[0].get('endcard') == {'title': '冰激凌', 'line': '2026年4月'} and newp['endcard'] is True, str(tasks[0].get('endcard')))
newp2, tasks2, _ = _core.confirm_plan(params, {'endcard': False})
check('关掉后任务上没有字卡，再报价也记得是关的', 'endcard' not in tasks2[0] and newp2['endcard'] is False and _core.confirm_plan(newp2, {})[1][0].get('endcard') is None)

from _plan import new_plan_job
db = LocalDB(':memory:'); blob = LocalBlob(td / 'req', td / 'out')
img = 'data:image/jpeg;base64,' + __import__('base64').b64encode(sample_mp4 and b'\xff\xd8\xff\xd9').decode()
j = new_plan_job({'prompt': '海边', 'images': [img, img, img], 'dates': ['2026-04-03', '2026:04:03', 'x'], 'duration': 10}, db, blob)
check('拍摄日期只收合法格式，对不上的当没有', j['params'].get('photo_dates') == ['2026-04-03', '', ''], str(j['params'].get('photo_dates')))
j = new_plan_job({'prompt': '海边', 'images': [img], 'duration': 10}, db, blob)
check('没有日期就不存这一项', 'photo_dates' not in j['params'])

vid = td / 'v.mp4'; subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0xA0B4C8:s=640x360:d=8:r=24', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(vid)], check=True)
def luma(f, t):
    raw = subprocess.run([ffmpeg_bin(), '-v', 'error', '-ss', str(t), '-i', str(f), '-frames:v', '1', '-vf', 'scale=64:36,format=gray', '-f', 'rawvideo', '-'], capture_output=True).stdout
    return sum(raw) / max(1, len(raw))
r1 = finish(vid, td / 'a.mp4', False, [], {'title': '海边的冰激凌时光', 'line': '2026年4月'}); r0 = finish(vid, td / 'b.mp4', False, [])
check('后期加了字卡、时长不变', r1['end'] and not r0['end'] and abs(probe(td / 'a.mp4')['dur'] - 8) < .1, str(r1))
check('前面画面不受影响', abs(luma(td / 'a.mp4', 3) - luma(td / 'b.mp4', 3)) < 2)
check('最后几秒压暗、最后淡出到黑', luma(td / 'a.mp4', 6.5) < luma(td / 'b.mp4', 6.5) - 8 and luma(td / 'a.mp4', 7.95) < 40, f'{luma(td / "a.mp4", 6.5):.0f} {luma(td / "b.mp4", 6.5):.0f} {luma(td / "a.mp4", 7.95):.0f}')
a = endcard({'title': '海{边}\\n的', 'line': '2026年4月'}, 8, 1920, 1080)
check('字卡：特殊符号不破坏格式、放在下三分之一（不挡脸）', '{边}' not in a and '\\pos(960,842)' in a, a[-200:])
check('太短的片（<5 秒）不打字卡', endcard({'title': 'x'}, 4, 640, 360) == '')
src = (ROOT / 'simple.html').read_text(encoding='utf-8')
check('分镜卡上有开关和片名框，拍摄日期在缩图前读出来', all(w in src for w in ['id="sbEnd"', 'id="sbEndT"', 'c.endcard=', "p.endcard===true?'checked':''", 'MyLib.exifDate(f)', "dates:S.photos.map"]))

# ======================= ③ 经验库 =======================
ldb = LocalDB(':memory:')
rev = lambda *iss: {'issues': [dict(seg=s, type=k, severity=v, desc=d) for s, k, v, d in iss]}
_lessons.note_review(ldb, 'kling', rev((1, '人物', 'high', '妈妈的脸变了'), (2, '运镜', 'low', '镜头自己推近')))
check('记一次：还不够格写进提示词（偶发一次不算）', _lessons.hints(ldb, 'kling') == '')
_lessons.note_review(ldb, 'kling', rev((1, '人物', 'high', '爸爸转身后脸变了')))
h = _lessons.hints(ldb, 'kling')
check('同类在 2 部片出现：写进这个模型的提示词（只写类别和通用规则，不带具体例子）', '人物' in h and _lessons.RULES['人物'] in h and '爸爸转身后脸变了' not in h and '运镜' not in h, h)
check('别的模型不受影响', _lessons.hints(ldb, 'veo') == '')
check('复核出错的不记', (_lessons.note_review(ldb, 'kling', {'error': 'x', 'issues': [{'type': '人物'}]}), _lessons.view(ldb)[0]['n'])[1] == 2)
tk = dict(issues=[dict(who='ai', type='人物', desc='脸变了'), dict(who='user', desc='佛珠太大')],
          triage=[dict(edits=[dict(zh='原来写「turns around」→ 现在「turns head slightly, face stays to camera」')])])
_lessons.note_redo(ldb, 'kling', [(0, tk)], rev((2, '运镜', 'low', 'x')))
v = {x['type']: x for x in _lessons.view(ldb) if x['tool'] == 'kling'}
check('重做后这类问题在那一段消失了：记下当时的改法', 'turns head slightly' in v['人物']['fix'][0]['text'], str(v['人物']))
check('用户自己指出的问题也记（算严重）', v[_lessons.USER]['n'] == 1 and v[_lessons.USER]['high'] == 1 and v[_lessons.USER]['eg'] == ['佛珠太大'])
_lessons.note_redo(ldb, 'kling', [(0, tk)], rev())
check('同一版只算一次', {x['type']: x for x in _lessons.view(ldb)}[_lessons.USER]['n'] == 1 and tk['lesson'])
tk2 = dict(issues=[dict(who='ai', type='运镜', desc='推近')], triage=[dict(edits=[dict(zh='改成固定机位')])])
_lessons.note_redo(ldb, 'kling', [(1, tk2)], rev((2, '运镜', 'high', '还是在推')))
check('问题还在就不记这条改法', {x['type']: x for x in _lessons.view(ldb)}['运镜']['fix'] == [])
check('改法原文不写进提示词（只给页面看）', '人物' in _lessons.hints(ldb, 'kling') and 'turns head slightly' not in _lessons.hints(ldb, 'kling'))
_lessons.toggle(ldb, 'kling', '人物', True)
check('专业版停用一条：不再写进提示词', '人物' not in _lessons.hints(ldb, 'kling') and {x['type']: x for x in _lessons.view(ldb)}['人物']['off'])
check('停用不存在的条目报错', raises(lambda: _lessons.toggle(ldb, 'kling', '不存在', True), LookupError))
_lessons.toggle(ldb, 'kling', '人物', False)
for k in range(9):
    for j in 'ab':
        _lessons.note_review(ldb, 'kling', rev((1, f'类{k}', 'low', 'x')), job=f'T{k}{j}')
check('每个模型最多提醒 3 条', _lessons.hints(ldb, 'kling').count('\n- ') == 3)
check('存在 MyVideoWorker 的 lessons 行（不新建表），心跳行不受影响', ldb.q("SELECT id FROM MyVideoWorker")[0] == [{'id': 'lessons'}])
from lessons import handle as lessons_api
check('接口：看清单、停用', lessons_api(ldb)['min'] == 2 and lessons_api(ldb, {'op': 'toggle', 'tool': 'kling', 'type': '运镜', 'off': True})['items'])
check('重做时问题带上类型（才知道修好的是哪类）', "type=x.get('type')" in (ROOT / 'api/_redo.py').read_text(encoding='utf-8'))
w_src = (ROOT / 'worker.py').read_text(encoding='utf-8'); r_src = (ROOT / 'segredo.py').read_text(encoding='utf-8'); p_src = (ROOT / 'planner.py').read_text(encoding='utf-8')
check('首次写提示词和重做都带经验；复核、重做后都记账；动画不记', "lessons=self.hints(tool)" in w_src and "lessons=self.hints(tool, job['params'].get('mode'))" in r_src and 'note_redo' in r_src
      and "if p.get('mode') != 'anime'" in w_src and "{(chr(10) + lessons + chr(10)) if lessons else ''}" in p_src)
check('专业版有经验库页', all(w in (ROOT / 'studio.html').read_text(encoding='utf-8') for w in ['data-page="lessons"', "fetch('/api/lessons'"]))

# ======================= ① 难的一段先拍 =======================
def tasks_for(n=4, dur=30, tool='kling'):
    p = _core.plan({'tools': [tool], 'image_count': n, 'resolution': '1080p', 'duration': dur, 'ratio': '4:3'})
    return _core.make_tasks(p)
ph = [dict(people_count=0), dict(people_count=0), dict(people_count=4), dict(people_count=4)]
t = tasks_for()[0]
check('选最难的一段：人多的那段（图3→图4）', scout_pick(t, ph) == 2, str(scout_pick(t, ph)))
t2 = tasks_for()[0]; t2['segs'][0]['beat'] = '妈妈转身，然后弯腰，接着捡起，随后递给，再笑，同时挥手'
check('人一样多时，动作塞得满的那段更难', scout_pick(t2, [dict(people_count=2)] * 4) == 0)
check('两段以内不先试', scout_pick(tasks_for(3, 20)[0], ph) is None)
check('剩下的段不到 $1 不先试', scout_pick(dict(tasks_for()[0], usd_est=0.9), ph) is None)
check('动画剩下的够 $1 也先试（2026-12-22 放开）；已经提交过的不先试', scout_pick(dict(tasks_for()[0], anime=True), ph) is not None
      and scout_pick(dict(t, segs=[dict(s, task_id='x') if s['i'] == 0 else s for s in t['segs']]), ph) is None)

class Cp:
    def __init__(self): self.calls = []
    def submit(self, base, token, task, prompt, ratio_req, images): self.calls.append(task['seg']); return f'tid{task["seg"]}', None, task['ratio']
    def check(self, base, token, tool, tid): return {'status': 'done', 'video_url': f'fake://{tool}/{tid}', 'usd': 1.9}
    def get(self, url): return sample_mp4(2, False, '320x240')
def pipe_of(cp, scout):
    return Pipeline(base='b', token='t', submit=cp.submit, check=cp.check, get=cp.get, outdir=td / 'o', cine=False, scout=scout,
                    publish=lambda t, local, src: 'local://' + Path(local).name, log=lambda *a: None, check_s=0, sleep=lambda s: None)
IM = [b'\xff\xd8\xff\xd9'] * 4
(td / 'o').mkdir(exist_ok=True)
import pipeline
pipeline.framed = lambda img, ratio, photo=None: img   # 假照片不裁
seen = []
cp = Cp(); ts = tasks_for(); pipe_of(cp, lambda j, t, s: seen.append(s['i']) or []).run('J1', ts, 'x', '4:3', IM, save=lambda: None, audio=False, n_img=4, photos=ph)
check('没问题：先拍最难的第 3 段，看过再拍其余，最后照常出片', cp.calls[0] == 2 and seen == [2] and sorted(cp.calls) == [0, 1, 2] and ts[0]['status'] == 'done'
      and ts[0]['scout']['state'] == 'ok', f'{cp.calls} {ts[0]["status"]}')
cp = Cp(); ts = tasks_for(); pipe_of(cp, lambda j, t, s: ['人物：妈妈的脸变了']).run('J2', ts, 'x', '4:3', IM, save=lambda: None, audio=False, n_img=4, photos=ph)
t = ts[0]
check('有严重问题：只拍了那一段就停下，其余的段挂起、没提交没扣钱', cp.calls == [2] and t['status'] == 'held' and [s['status'] for s in t['segs']] == ['held', 'held', 'done']
      and t['scout']['state'] == 'ask' and t['scout']['issues'] == ['人物：妈妈的脸变了'], f'{cp.calls} {[s["status"] for s in t["segs"]]}')
cp = Cp(); ts = tasks_for()
def boom(j, t, s): raise RuntimeError('AI 账号满了')
pipe_of(cp, boom).run('J3', ts, 'x', '4:3', IM, save=lambda: None, audio=False, n_img=4, photos=ph)
check('检查不了（AI 满了）：不拦着，照常拍完', sorted(cp.calls) == [0, 1, 2] and ts[0]['status'] == 'done')
cp = Cp(); ts = tasks_for(); pipe_of(cp, None).run('J4', ts, 'x', '4:3', IM, save=lambda: None, audio=False, n_img=4, photos=ph)
check('没配置检查（老流程）：不先试，按顺序拍', cp.calls == [0, 1, 2] and 'scout' not in ts[0])

# 用户回答：继续 / 不拍
jdb = LocalDB(':memory:')
def held_job(jid):
    cp = Cp(); ts = tasks_for(); pipe_of(cp, lambda j, t, s: ['人物：脸变了']).run(jid, ts, 'x', '4:3', IM, save=lambda: None, audio=False, n_img=4, photos=ph)
    jdb.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks) VALUES (?,?,?,?,?,?,?)',
          [jid, time.time(), time.time(), 'held', 'x', json.dumps({'mode': 'storyboard'}), json.dumps(ts)])
    return ts
held_job('20261220-100000-aaaaaa')
j = _redo.request(jdb, '20261220-100000-aaaaaa', {'op': 'scout', 'n': 0, 'go': True}, 30, read_job)
check('照样拍完：剩下的段回到排队，任务重新排队给 Mac（不重新报价）', j['status'] == 'queued' and [s['status'] for s in j['tasks'][0]['segs']] == ['queued', 'queued', 'done']
      and j['tasks'][0]['status'] == 'running' and j['tasks'][0]['scout']['state'] == 'go')
cp = Cp(); ts = j['tasks']; pipe_of(cp, lambda jj, t, s: ['不该再查']).run('J5', ts, 'x', '4:3', IM, save=lambda: None, audio=False, n_img=4, photos=ph)
check('Mac 接着拍：只拍剩下两段，不再停', sorted(cp.calls) == [0, 1] and ts[0]['status'] == 'done', f'{cp.calls} {ts[0]["status"]}')
held_job('20261220-100000-bbbbbb')
j = _redo.request(jdb, '20261220-100000-bbbbbb', {'op': 'scout', 'n': 0, 'go': False}, 30, read_job)
check('先不拍了：剩下的段作废不扣钱，说清楚拍好的那段在哪', j['status'] == 'failed' and [s['status'] for s in j['tasks'][0]['segs']] == ['skipped', 'skipped', 'done']
      and '没有扣钱' in j['tasks'][0]['error'] and '第 3 段' in j['tasks'][0]['error'])
check('不是在等决定的任务不能回答', raises(lambda: _redo.request(jdb, '20261220-100000-bbbbbb', {'op': 'scout', 'n': 0, 'go': True}, 30, read_job), PermissionError))
check('页面：等你决定的卡片、两个按钮、历史里标红', all(w in src for w in ["held:['等你决定'", 'scoutHtml(t,ti)', 'data-scout=', "op:'scout'", "held:'等你决定'", "t.status==='held'){title='⏸"]))
check('Mac：停下时不删照片缓存、不做成片复核', "if any(t['status'] == 'held' for t in job['tasks'])" in w_src and w_src.index("t['status'] == 'held'") < w_src.index('self.settle(job, images)'))

print('\n' + ('全部通过' if not fails else f'失败 {len(fails)}')); sys.exit(1 if fails else 0)

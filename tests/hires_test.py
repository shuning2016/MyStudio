"""480p 试片 → 按复核问题重写提示词 → 重做 → 变清晰（放大 / 用草稿正式出片）。假 Compass + ffmpeg 真视频，不花钱。
运行：python3 tests/hires_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
from _mvqueue import LocalDB                  # noqa: E402
from _plan import new_plan_job                 # noqa: E402
from _confirm import confirm                   # noqa: E402
from _job import read_job                      # noqa: E402
import worker, _redo, _core, _compass         # noqa: E402
from planner import Planner                   # noqa: E402
from pipeline import probe, ffmpeg_bin        # noqa: E402
from media_fixture import sample_mp4          # noqa: E402
from fakes import FakeCompassAI, FakeVideo    # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')


def err(fn):
    try:
        fn(); return ''
    except Exception as e:
        return f'{type(e).__name__}: {e}'


class FakeBlob:
    def __init__(self): self.files = {}; self.deleted = []
    def put(self, pathname, data, ct, ttl_days=None):
        url = f'https://blob.test/{pathname}?n={len(self.files)}'; self.files[url] = data; return url
    def delete(self, urls):
        for u in urls: self.files.pop(u, None); self.deleted.append(u)


class Video(FakeVideo):
    def __init__(self): super().__init__(); self.full = []; self.reject_at = None
    def submit(self, base, token, task, prompt, ratio, images):
        self.full.append(dict(task=task, prompt=prompt, images=images))
        if self.reject_at == len(self.full):
            return None, '模拟拒绝', task['ratio']
        return super().submit(base, token, task, prompt, ratio, images)


ISSUES = [dict(seg=2, t=6.5, severity='high', type='人物', desc='人数突变', fix='保持十位以上'),
          dict(seg=2, t=8, severity='low', type='物体', desc='水柱来源不明', fix='从莲池掬水'),
          dict(seg=1, t=2, severity='low', type='人物', desc='后排叠影', fix='人物各自清晰')]


def jpeg(color):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=600x800', '-frames:v', '1', str(f)], check=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()


PICS = [jpeg(c) for c in ('red', 'green', 'blue')]


def drain(w):
    w.tick()
    for _ in range(6000):   # 机器忙时 24 秒不够（2026-12-22 并行跑全量时超时），等到 2 分钟
        if not w.active: return
        time.sleep(0.02)


def done_job(res='480p', tools=('seedance',), pics=3, dur=10, sound='music'):
    db, blob, vid, ai = LocalDB(':memory:'), FakeBlob(), Video(), FakeCompassAI(people=False)
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=lambda u: blob.files[u] if u in blob.files else sample_mp4(5, False),
                      submit=vid.submit, check=vid.check, poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    j = new_plan_job({'prompt': '三幅图转景', 'images': PICS[:pics], 'duration': dur, 'tools': list(tools), 'resolution': res, 'sound': sound}, db, blob)
    drain(w); confirm(db, j['id'], {}); drain(w); j = read_job(db, j['id'])
    j['tasks'][0]['review'] = dict(verdict='minor', summary='', issues=[x for x in ISSUES if x['seg'] <= len(j['tasks'][0]['segs'])], frames=1, photos=0)
    db.q('UPDATE MyVideoJob SET tasks=? WHERE id=?', [json.dumps(j['tasks']), j['id']])
    return db, blob, vid, ai, w, j


def R(db, jid, **k):
    return _redo.request(db, jid, dict(id=jid, n=0, **k), 30, read_job)


# 1 价格（都按 2026-12-18 的实际账单 / 官方标价核对）
P = lambda r: _core.per_second_usd('seedance', r, False)
check('Seedance 单价：480p / 720p / 1080p 和实际账单差不到 1.5%', abs(P('480p') * 4 / .4155 - 1) < .015 and abs(P('720p') * 20 / 4.6709 - 1) < .015 and abs(P('1080p') * 4 / 2.2982 - 1) < .015)
check('4K 20 秒约 $18.3（原来错报成约 $45）', 18 < P('4k') * 20 < 18.6, P('4k') * 20)

import skillbook                              # noqa: E402
check('AI 按上限写满的提示词，页面不会拒收', all(_redo.PROMPT_MAX[k] >= v + (0 if k == 'kling' else skillbook.REVISE_SLACK) for k, v in skillbook.BUDGET.items()))

# 2 发给 Compass 的请求格式（和实测通过的一致）
sent = []
class Ok:
    status_code = 200; text = '{}'
    def json(self): return {'id': 'x1'}
real = _compass.requests.post
_compass.requests.post = lambda url, headers=None, json=None, timeout=None: (sent.append(json), Ok())[1]
try:
    img = base64.b64decode(PICS[0].split(',')[1])
    base_task = dict(tool='seedance', ratio='3:4', duration=5, audio=False)
    _compass.submit('b', 't', dict(base_task, resolution='480p'), 'p', '3:4', [img])
    _compass.submit('b', 't', dict(base_task, resolution='720p'), 'p', '3:4', [img])
    _compass.submit('b', 't', dict(tool='seedance', ratio='3:4', resolution='1080p', draft_id='d1'), '', None, [])
    _compass.submit('b', 't', dict(tool='enhance', ref_video='https://v', tier='professional', resolution='1080p'), '', None, [])
finally:
    _compass.requests.post = real
check('480p 按草稿提交，其他清晰度不是草稿', sent[0].get('draft') is True and 'draft' not in sent[1])
check('正式出片只带草稿编号和清晰度（多传会报错）', sent[2] == {'model': _core.TOOLS['seedance']['model'], 'content': [{'type': 'draft_task', 'draft_task': {'id': 'd1'}}], 'resolution': '1080p'}, sent[2])
check('放大请求格式', sent[3] == {'model': 'byteplus-video-quality-enhancement', 'video_url': 'https://v', 'tool_version': 'professional', 'scene': 'aigc', 'resolution': '1080p'}, sent[3])

# 3 480p 试片
db, blob, vid, ai, w, j = done_job(); jid = j['id']; t = j['tasks'][0]
check('480p 试片做好，两段都记下草稿编号', j['status'] == 'done' and len(t['segs']) == 2 and all(s.get('draft') and s.get('task_id') for s in t['segs']), t.get('error'))

# 4 勾选复核问题 → 先写新提示词，不提交视频
n0 = len(vid.full); old = t['segs'][1]['prompt_en']
q = R(db, jid, op='quote', segs=[0, 1], mode='seedance')
check('几段一起报价：视频按段相加、复核只算一次', abs(q['usd'] - (q['video_usd'] + .56 + q['review_usd'])) < .011 and q['write_usd'] == .56, q)
check('勾选的问题不在选中的段里 → 拒绝', '第 1 段' in err(lambda: R(db, jid, op='prompts', segs=[1], mode='seedance', issues=[2])))
check('编号不存在 → 拒绝', 'ValueError' in err(lambda: R(db, jid, op='prompts', segs=[1], mode='seedance', issues=[9])))
check('什么都没选没写 → 拒绝', '还没写' in err(lambda: R(db, jid, op='prompts', segs=[1], mode='seedance', issues=[])))
check('价格对不上 → 不提交', '价格有变化' in err(lambda: R(db, jid, op='redo', segs=[1], mode='seedance', issues=[0], expect=.01)) and read_job(db, jid)['status'] == 'done')
R(db, jid, op='prompts', segs=[0, 1], mode='seedance', issues=[0, 2], note='镜头平稳', expect=.56)
check('写提示词时不能再点别的', 'PermissionError' in err(lambda: R(db, jid, op='hd', k='up-std')))
drain(w); j = read_job(db, jid); t = j['tasks'][0]; fx = t['fix']
check('新提示词写好，没有提交任何视频', fx['status'] == 'ready' and all(x['prompt'].startswith('SCENE') for x in fx['items']) and len(vid.full) == n0 and j['status'] == 'needs_fix', fx)   # 复核里有严重问题：待处理（2026-12-22 质检闭环）
asks = [x for x in ai.texts if '<old_prompt>' in x]
check('只带选中的问题：第 2 段有「人数突变」、没有没勾的「水柱」', len(asks) == 2 and '人数突变' in asks[1] and '保持十位以上' in asks[1] and '水柱' not in asks[1] and '人数突变' not in asks[0])
check('带上原来的提示词和补充要求', old[:60] in asks[1] and '镜头平稳' in asks[1])
check('问题的时间换算成这一段里的秒数', '本段第 1.5 秒' in fx['items'][1]['note'], fx['items'][1]['note'])

check('改写请求要求只改该改的句子，并留下旧版供对比', 'mystudio-prompt-revision' in asks[1] and fx['items'][1]['old'] == old and len(fx['items'][1]['triage']) == 2)
check('记下改写时用了哪些 skill', [x['name'] for x in fx['skills_used']] == ['mystudio-prompt-revision'] and fx['skills_used'][0]['chars'] > 2000)

# 4b 用户自己看出的问题
R(db, jid, op='drop_fix'); n_ai = len(ai.texts)
R(db, jid, op='issue_add', seg=1, at=2.5, desc='转身太快看不清脸'); jj = R(db, jid, op='issue_add', seg=1, desc='整体偏暗')
mine = jj['tasks'][0]['my_issues']
check('加两条（一条有秒数、一条整段），存在任务上、不花钱', [x['at'] for x in mine] == [2.5, None] and read_job(db, jid)['status'] == 'needs_fix' and len(ai.texts) == n_ai)
check('空的、超出这段时间的不收', '写一句' in err(lambda: R(db, jid, op='issue_add', seg=1, desc=' ')) and '之内' in err(lambda: R(db, jid, op='issue_add', seg=1, at=99, desc='x')))
check('自己加的问题不在选中的段 → 拒绝；编号不存在 → 拒绝', '第 2 段' in err(lambda: R(db, jid, op='prompts', segs=[0], mode='seedance', issues=[mine[0]['id']])) and '刷新' in err(lambda: R(db, jid, op='prompts', segs=[1], mode='seedance', issues=['u0'])))
jj = R(db, jid, op='issue_del', issue=mine[1]['id']); check('可以删掉', [x['id'] for x in jj['tasks'][0]['my_issues']] == [mine[0]['id']])
R(db, jid, op='prompts', segs=[0, 1], mode='seedance', issues=[0, 2, mine[0]['id']]); drain(w); fx = read_job(db, jid)['tasks'][0]['fix']
asks = [x for x in ai.texts if '<old_prompt>' in x]
check('AI 的问题和自己的问题一起交给改写', '人数突变' in asks[-1] and 'written by the USER] at 2.5s: 转身太快看不清脸' in asks[-1] and fx['status'] == 'ready', fx)

# 5 改一改 → 用新提示词重做
q = R(db, jid, op='quote', fix=True, segs=[0, 1], mode='seedance')
check('重做报价不再算写提示词的钱', q['prompt_usd'] == 0)
check('提示词清空 → 拒绝', '个字符' in err(lambda: R(db, jid, op='redo_fix', prompts={'1': ''}, expect=q['usd'])))
R(db, jid, op='redo_fix', prompts={'1': fx['items'][1]['prompt'] + ' EDITED BY USER'}, expect=q['usd'])
n_ai = len(asks); drain(w); j = read_job(db, jid); t = j['tasks'][0]; sub = vid.full[n0:]
check('两段都重做，用的是看过、改过的提示词，没有再写一遍', len(sub) == 2 and sub[1]['prompt'].endswith('EDITED BY USER') and len([x for x in ai.texts if '<old_prompt>' in x]) == n_ai, len(sub))
check('重做后自动进入第 2 轮：上一轮的问题数留底', t.get('round') == 2 and t['rounds'][0]['round'] == 1 and t['rounds'][0]['issues'] == 3, str(t.get('rounds')))
check('重做仍是 480p 草稿，自动换上新版本，新提示词面板收起', all(s['pick'] == 1 and s['takes'][1].get('draft') for s in t['segs']) and 'fix' not in t)

check('重做后标出“已交给版本 2”', t['my_issues'][0]['used'] == 2, t['my_issues'])

# 6 变清晰：放大
opts = {o['k']: o for o in R(db, jid, op='hd_quote')['options']}
check('四个选项都可用，放大远比正式出片便宜', set(opts) == {'up-pro', 'up-std', 'final-1080p', 'final-4k'} and not any(o['why'] for o in opts.values() if 'why' in o) and opts['up-pro']['usd'] < opts['final-1080p']['usd'] / 5, opts)
before = t['video']; n0 = len(vid.full)
R(db, jid, op='hd', k='up-pro', expect=opts['up-pro']['usd']); drain(w)
j = read_job(db, jid); t = j['tasks'][0]; h = t['hd'][0]
check('放大完成：只提交 1 次，原成片不动', h['status'] == 'done' and len(vid.full) == n0 + 1 and t['video'] == before and j['status'] == 'done' and Path(h['local']).is_file(), h)
check('放大版保留配乐', probe(h['local'])['audio'])
ref = vid.full[-1]['task']['ref_video']
check('交给放大模型的原片用完就删', ref.startswith('https://blob.test/') and ref in blob.deleted)
check('费用单独记账', t['usd_hd'] == .5)
check('同一种不让重复做', '已经做过' in err(lambda: R(db, jid, op='hd', k='up-pro')))

# 7 正式出 1080p：用现在选中版本的草稿
n0 = len(vid.full); want = [s['takes'][1]['task_id'] for s in t['segs']]
R(db, jid, op='hd', k='final-1080p'); drain(w); j = read_job(db, jid); t = j['tasks'][0]; h = t['hd'][1]
check('正式出片用的是重做后那版的草稿，一段一个', [x['task']['draft_id'] for x in vid.full[n0:]] == want and h['status'] == 'done', h)
check('正式版拼好、配上原来的音乐', probe(h['local'])['audio'] and abs(probe(h['local'])['dur'] - 10) < .5)

# 8 换回旧版本后，高清版标成旧的，可以再做
R(db, jid, op='pick', seg=0, take=0); drain(w); t = read_job(db, jid)['tasks'][0]
check('换段后高清版标为旧的', all(h.get('stale') for h in t['hd']) and not _redo.hd_options(t, 30)[0].get('why'))

# 9 有一段被拒：后面的段不再提交
vid.reject_at = len(vid.full) + 1; n0 = len(vid.full)
R(db, jid, op='hd', k='final-4k'); drain(w); j = read_job(db, jid); h = j['tasks'][0]['hd'][2]
check('第 1 段被拒 → 不再提交第 2 段，原成片不受影响', len(vid.full) == n0 + 1 and h['status'] == 'failed' and '模拟拒绝' in h['error'] and j['status'] == 'done', h)

# 10 重启：提交到一半的不重提；草稿过期；换过别的模型
vid.reject_at = None
R(db, jid, op='hd', k='up-std'); jj = read_job(db, jid); jj['tasks'][0]['hd'][3]['parts'][0]['status'] = 'submitting'; jj['tasks'][0]['hd'][3]['status'] = 'running'
db.q("UPDATE MyVideoJob SET status='redoing', tasks=? WHERE id=?", [json.dumps(jj['tasks']), jid]); n0 = len(vid.full); w.resume()
for _ in range(400):
    if not w.active: break
    time.sleep(.02)
j = read_job(db, jid)
check('重启：提交中断的标“未知”，不重新提交', j['tasks'][0]['hd'][3]['status'] == 'unknown' and len(vid.full) == n0 and j['status'] == 'done', j['tasks'][0]['hd'][3])
t = j['tasks'][0]; late = {o['k']: o.get('why') for o in _redo.hd_options(t, 30, now=time.time() + 15 * 86400)}
check('草稿过期：只能放大', '失效' in (late['final-1080p'] or '') and not late['up-pro'])
t['segs'][0]['takes'].append(dict(k=2, tool='veo', status='done', task_id='v', dur=4)); t['segs'][0]['pick'] = 2
check('有一段换成了 Veo：只能放大', '不是' in {o['k']: o.get('why') for o in _redo.hd_options(t, 30)}['final-1080p'])

# 11 重写失败：不花视频的钱，可以关掉
ai.direct = 'fail'; n0 = len(vid.full)
R(db, jid, op='prompts', segs=[1], mode='veo', note='再试'); drain(w); ai.direct = 'ok'; fx = read_job(db, jid)['tasks'][0]['fix']
check('提示词没写成：说明原因，没提交视频', fx['status'] == 'failed' and '没有提交视频' in fx['error'] and len(vid.full) == n0)
check('没写好时不能拿来重做；可以关掉', 'ValueError' in err(lambda: R(db, jid, op='redo_fix')) and 'fix' not in R(db, jid, op='drop_fix')['tasks'][0] and read_job(db, jid)['status'] == 'done')

# 12 只有一段的视频：重做后原片还在，能换回来
db, blob, vid, ai, w, j = done_job('1080p', ('kling',), 1, 5, 'silent'); jid = j['id']
first = Path(j['tasks'][0]['segs'][0]['local']).read_bytes()   # 原片（电影化后期之前另存的那份）
check('一段的视频：原片另存，成片是做过后期的', j['tasks'][0]['segs'][0]['local'] != j['tasks'][0]['local'] and j['tasks'][0].get('cine'))
check('1080p 的成片没有“变清晰”', R(db, jid, op='hd_quote')['options'] == [])
R(db, jid, op='redo', seg=0, mode='kling', note='x'); drain(w); s = read_job(db, jid)['tasks'][0]['segs'][0]
check('一段的视频重做后，原片没有被盖掉', s['pick'] == 1 and Path(s['takes'][0]['local']).read_bytes() == first and s['takes'][0]['local'] != read_job(db, jid)['tasks'][0]['local'])

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

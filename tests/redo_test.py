"""单段重做 + 多版本挑选：先真走一遍生成（假 Compass + ffmpeg 真视频），再只重做一段、换回旧版本、各种出错情况。
运行：python3 tests/redo_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
from _mvqueue import LocalDB                  # noqa: E402
from _plan import new_plan_job                 # noqa: E402
from _confirm import confirm                   # noqa: E402
from _job import read_job                      # noqa: E402
import worker, _redo                          # noqa: E402
from planner import Planner                   # noqa: E402
from pipeline import framed, probe, ffmpeg_bin        # noqa: E402
from media_fixture import sample_mp4          # noqa: E402
from fakes import FakeCompassAI, FakeVideo    # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def raises(fn, exc):
    try:
        fn(); return False
    except exc:
        return True


class FakeBlob:
    def __init__(self): self.files = {}; self.deleted = []
    def put(self, pathname, data, ct, ttl_days=None):
        url = f'https://blob.test/{pathname}?n={len(self.files)}'; self.files[url] = data; return url
    def delete(self, urls):
        for u in urls: self.files.pop(u, None); self.deleted.append(u)


def jpeg_url(color):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=600x800', '-frames:v', '1', str(f)], check=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()


class Video(FakeVideo):
    """记下每次提交的完整参数；可设定下一次提交被拒。"""
    def __init__(self): super().__init__(); self.full = []; self.reject = False
    def submit(self, base, token, task, prompt, ratio, images):
        self.full.append(dict(task=task, prompt=prompt, images=images))
        if self.reject:
            self.reject = False; return None, '模拟拒绝', task['ratio']
        return super().submit(base, token, task, prompt, ratio, images)


def setup():
    db, blob, vid, ai = LocalDB(':memory:'), FakeBlob(), Video(), FakeCompassAI()
    lens = iter([5, 6, 7, 5, 6, 7, 5, 6, 7])
    get = lambda u: blob.files[u] if u in blob.files else sample_mp4(next(lens, 5), False)
    out = tempfile.mkdtemp()
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', out, http_get=get, submit=vid.submit, check=vid.check,
                      poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    return db, blob, vid, ai, w


def drain(w):
    w.tick()
    for _ in range(2400):   # 机器忙时 30 秒不够（2026-12-22 并行跑全量时超时），和 anime_test 一样等到 2 分钟
        if not w.active: return
        time.sleep(0.05)


def done_job():
    db, blob, vid, ai, w = setup()
    j = new_plan_job({'prompt': '鸭川散步', 'images': [jpeg_url(c) for c in ('red', 'green', 'blue')], 'duration': 20}, db, blob)
    drain(w); confirm(db, j['id'], {}); drain(w)
    return db, blob, vid, ai, w, read_job(db, j['id'])


R = lambda db, jid, **k: _redo.request(db, jid, dict(id=jid, n=0, **k), 30, read_job)

# 1 原片：分段保留、报价
db, blob, vid, ai, w, j = done_job()
t = j['tasks'][0]; jid = j['id']
check('先生成好一条 2 段的可灵视频（带配乐）', j['status'] == 'done' and len(t['segs']) == 2 and t.get('music') == 'ok', f"{j['status']} {t.get('error')}")
check('分段文件都还在', all(Path(s['local']).is_file() for s in t['segs']))
q = R(db, jid, op='quote', seg=1, mode='veo')
check('报价：Veo 无声 + 提示词 + 复核，标出时长会变', q['dur'] in (4, 6, 8) and q['usd'] > 0 and any('总长' in x for x in q['notes']), str(q))
qk = R(db, jid, op='quote', seg=1, mode='kling')
check('报价：可灵按原段时长', qk['dur'] == t['segs'][1]['duration'] and not qk['notes'], str(qk))
check('Seedance 只改几秒：时间超出这一段被拒', raises(lambda: R(db, jid, op='quote', seg=1, mode='seedance_edit', start=3, end=99), ValueError) and not raises(lambda: R(db, jid, op='quote', seg=1, mode='seedance_edit', start=1, end=3), ValueError))
qe = R(db, jid, op='quote', seg=1, mode='seedance_edit', start=1, end=3)
check('Seedance 只改几秒：比重新生成贵（原片秒数也计费）', qe['video_usd'] > R(db, jid, op='quote', seg=1, mode='seedance')['video_usd'])
check('不写哪里不好不让提交', raises(lambda: R(db, jid, op='redo', seg=1, mode='kling', note=' '), ValueError))
check('不存在的段被拒', raises(lambda: R(db, jid, op='redo', seg=9, mode='kling', note='x'), LookupError))
check('报价不改状态', read_job(db, jid)['status'] == 'done')

# 2 只重做第 1 段（可灵），首尾帧锁住接缝
n0 = len(vid.full); old_video = t['video']
j2 = R(db, jid, op='redo', seg=0, mode='kling', note='三个人要一起回头挥手')
check('提交后排队，记下版本 1（原片）+ 版本 2（排队）', j2['status'] == 'redo_queued' and [x['status'] for x in j2['tasks'][0]['segs'][0]['takes']] == ['done', 'queued'])
check('排队时再点被拦下（防重复扣费）', raises(lambda: R(db, jid, op='redo', seg=1, mode='kling', note='x'), PermissionError))
drain(w)
j = read_job(db, jid); t = j['tasks'][0]; s0 = t['segs'][0]
sub = vid.full[n0:]
check('只提交了 1 次视频', len(sub) == 1, str(len(sub)))
check('原照片留在 Mac 上，第一段开头用原照片（裁成成片的画幅）而不是视频截图', sub[0]['images'][0] == framed((Path(w.out) / f'{jid}_photo1.jpg').read_bytes(), 4 / 3) and (Path(w.out) / f'{jid}_photo3.jpg').is_file())
check('首帧 + 末帧都锁住（末帧 = 第 2 段开头）', len(sub[0]['images']) == 2 and sub[0]['task']['seg'] == 0 and sub[0]['task']['audio'] is False)
check('导演提示词带上了修改要求', any('三个人要一起回头挥手' in x for x in ai.texts if '<old_prompt>' in x))
check('新版本完成并自动选用', j['status'] == 'done' and s0['pick'] == 1 and s0['takes'][1]['status'] == 'done' and Path(s0['takes'][1]['local']).is_file(),
      str(s0['takes'][1]))
check('成片换成新拼的，长度 = 各段之和', t['video'] != old_video and abs(t['actual_duration'] - sum(_redo.seg_len(s) for s in t['segs'])) < 0.4,
      f"{t['actual_duration']} {[_redo.seg_len(s) for s in t['segs']]}")
check('重拼后仍有配乐（用留下的那首，没再买）', probe(t['local'])['audio'] and not any(u.get('step') == '配乐' for u in j['params']['ai_usage'][-3:]))
check('新版本和原片都有预览链接', all(x.get('url') for x in s0['takes']))
check('重做费用单独记账', t.get('usd_redo') == 0.5, str(t.get('usd_redo')))
check('有新版本就重新复核', j['params']['ai_usage'][-1]['step'] == '成片复核')

calls = []
w.library = type('L', (), {'skill': lambda self, i: (calls.append(i), ('我的镜头规则', 'MY OWN SKILL TEXT'))[1]})()
jj = read_job(db, jid); jj['params']['skill_assets'] = [{'id': 'sk1', 'name': '我的镜头规则'}]
db.q('UPDATE MyVideoJob SET params=? WHERE id=?', [json.dumps(jj['params']), jid])
R(db, jid, op='prompts', segs=[0], mode='kling', note='x'); drain(w); fx = read_job(db, jid)['tasks'][0]['fix']
check('重做时也带上从素材库自选的 skill', calls and 'MY OWN SKILL TEXT' in ai.texts[-1] and any(x['name'] == '我的镜头规则' for x in fx['skills_used']), str(fx)[:200])
R(db, jid, op='drop_fix'); j = read_job(db, jid)

# 3 换回原片：免费，不提交、不复核
n0 = len(vid.full); u0 = len(j['params']['ai_usage'])
R(db, jid, op='pick', seg=0, take=0); drain(w)
j = read_job(db, jid); t = j['tasks'][0]
check('换回版本 1：不花钱、不再复核', len(vid.full) == n0 and len(j['params']['ai_usage']) == u0 and t['segs'][0]['pick'] == 0 and j['status'] == 'done')
check('换回后成片长度回到原来', abs(t['actual_duration'] - sum(_redo.seg_len(s) for s in t['segs'])) < 0.4)
check('没生成成功的版本不能选', raises(lambda: R(db, jid, op='pick', seg=0, take=5), LookupError))

# 4 视频模型拒绝：版本标失败，成片不动
vid.reject = True; before = t['video']
R(db, jid, op='redo', seg=1, mode='veo', note='换成风景'); drain(w)
j = read_job(db, jid); t = j['tasks'][0]; tk = t['segs'][1]['takes'][-1]
check('被拒：版本失败并写原因，成片不变，任务回到 done', tk['status'] == 'failed' and tk['error'] == '模拟拒绝' and t['video'] == before and j['status'] == 'done')

# 5 导演提示词写不出：不提交
ai.direct = 'fail'; n0 = len(vid.full)
R(db, jid, op='redo', seg=1, mode='kling', note='再试'); drain(w); ai.direct = 'ok'
tk = read_job(db, jid)['tasks'][0]['segs'][1]['takes'][-1]
check('提示词没写成：不提交、不扣视频费', tk['status'] == 'failed' and '没有扣视频费' in tk['error'] and len(vid.full) == n0, tk.get('error'))

# 6 Seedance 只改几秒：原片交给它，用完删掉
n0 = len(vid.full)
R(db, jid, op='redo', seg=1, mode='seedance_edit', note='去掉飘带', start=0.5, end=1.5); drain(w)
j = read_job(db, jid); sub = vid.full[n0:]
check('编辑请求：带原片链接、时长 -1、不带首尾帧', len(sub) == 1 and sub[0]['task'].get('ref_video', '').startswith('https://blob.test/myvideo/ref/')
      and sub[0]['task']['duration'] == -1 and sub[0]['images'] == [] and '0.5 到 1.5 秒' in sub[0]['prompt'], str(sub[0]['task'] if sub else ''))
check('交出去的原片用完删掉', sub[0]['task']['ref_video'] in blob.deleted)
check('版本上限 6 个', raises(lambda: [R(db, jid, op='redo', seg=1, mode='kling', note='x') for _ in range(9)], (ValueError, PermissionError)))

# 7 重启：提交到一半的不重提
db2, blob2, vid2, ai2, w2, j = done_job(); jid2 = j['id']
R(db2, jid2, op='redo', seg=0, mode='kling', note='x')
jj = read_job(db2, jid2); jj['tasks'][0]['segs'][0]['takes'][1]['status'] = 'submitting'
db2.q("UPDATE MyVideoJob SET status='redoing', tasks=? WHERE id=?", [json.dumps(jj['tasks']), jid2])
n0 = len(vid2.full); w2.resume()
for _ in range(400):
    if not w2.active: break
    time.sleep(.05)
tk = read_job(db2, jid2)['tasks'][0]['segs'][0]['takes'][1]
check('重启：提交中断的标“未知”，不重新提交', tk['status'] == 'unknown' and len(vid2.full) == n0 and read_job(db2, jid2)['status'] == 'done', str(tk))

# 8 分段文件不在了：一分钱都不花
db3, blob3, vid3, ai3, w3, j = done_job(); jid3 = j['id']
for s in j['tasks'][0]['segs']:
    Path(s['local']).unlink()
n0 = len(vid3.full)
R(db3, jid3, op='redo', seg=1, mode='kling', note='x'); drain(w3)
tk = read_job(db3, jid3)['tasks'][0]['segs'][1]['takes'][-1]
check('分段文件没了：不提交，说明原因', tk['status'] == 'failed' and '不在 Mac 上' in tk['error'] and len(vid3.full) == n0, tk.get('error'))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

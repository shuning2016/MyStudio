"""看完图之后改设置 / 分镜文字：报价和生成都用最新的，不重新看图。
本地 SQLite + 假 Blob + 假 Compass，不连外部服务。运行：python3 tests/live_settings_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _library as lib                        # noqa: E402
import worker                                 # noqa: E402
from _mvqueue import LocalDB                  # noqa: E402
from _confirm import handle                    # noqa: E402
from fakes import FakeCompassAI, FakeVideo    # noqa: E402
from _job import read_job                      # noqa: E402
from media_fixture import sample_mp4          # noqa: E402
from pipeline import ffmpeg_bin               # noqa: E402
from _plan import new_plan_job                 # noqa: E402
from planner import Planner                   # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def raises(fn, exc=ValueError):
    try:
        fn(); return False
    except exc:
        return True


class FakeBlob:
    def __init__(self): self.files = {}
    def put(self, pathname, data, ct, ttl_days=None):
        u = f'https://blob.test/{len(self.files)}/{pathname}'; self.files[u] = data; return u
    def delete(self, urls):
        for u in urls: self.files.pop(u, None)


class Video(FakeVideo):
    def __init__(self): super().__init__(); self.tasks = []
    def submit(self, base, token, task, prompt, ratio, images):
        self.tasks.append(dict(task, ratio_req=ratio)); return super().submit(base, token, task, prompt, ratio, images)


def photo(color):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=600x800', '-frames:v', '1', str(f)], check=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()


PHOTOS = [photo(c) for c in ('red', 'green', 'blue')]


def drain(w):
    w.tick()
    for _ in range(1200):
        if not w.active: return
        time.sleep(0.03)


def planned(duration=20, **k):
    """看完图、分镜写好、等确认的一单。"""
    db, blob, vid, ai = LocalDB(':memory:'), FakeBlob(), Video(), FakeCompassAI()
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=lambda u: blob.files.get(u) or sample_mp4(2, True),
                      submit=vid.submit, check=vid.check, poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    j = new_plan_job(dict({'prompt': '鸭川散步', 'images': PHOTOS, 'duration': duration}, **k), db, blob); drain(w)
    return db, vid, ai, w, j['id']


looks = lambda ai: sum('"photos"' in x for x in ai.texts)            # 看图次数
Q = lambda db, jid, **c: handle(db, {'id': jid, 'op': 'quote', 'choice': c})

# 1 报价跟着最新设置走，且不改任务
db, vid, ai, w, jid = planned()
base = Q(db, jid)
check('不改设置：按推荐的可灵 20 秒', [x['tool'] for x in base['plan']] == ['kling'] and base['total'] == 4.46 and base['missing'] == [], str(base['total']))
prices = {n: Q(db, jid, **c)['total'] for n, c in {
    '10 秒': dict(duration=10), '2 条': dict(count=2), '无声': dict(sound='silent'), 'Veo': dict(tools=['veo']),
    'Veo 4K': dict(tools=['veo'], resolution='4k'), 'Seedance': dict(tools=['seedance']), '可灵 + Veo': dict(tools=['kling', 'veo'])}.items()}
check('时长、条数、声音、工具、清晰度每一项都会改变价格', len(set(prices.values()) | {base['total']}) == 8 and prices['10 秒'] < base['total'] < prices['2 条'], str(prices))
check('空的工具列表 = 用 AI 推荐的', Q(db, jid, tools=[])['plan'][0]['tool'] == 'kling')
check('报价不改任务、不提交视频、不重新看图', read_job(db, jid)['params']['duration'] == 20 and vid.calls == [] and looks(ai) == 1)
check('不支持的清晰度被拒', raises(lambda: Q(db, jid, resolution='8k')))

# 2 时长变短、分镜和风格改写、比例、条数、想法：全部用最新的
q = Q(db, jid, duration=10, ratio='9:16', count=2, sound='silent', tools=['seedance'], resolution='720p')
ch = dict(duration=10, ratio='9:16', count=2, sound='silent', tools=['seedance'], resolution='720p', style='水墨画风', prompt='新的想法：雪中散步',
          beats={'0-1': '改后的第一段', '1-2': '改后的第二段'})
check('价格对不上就不提交', raises(lambda: handle(db, {'id': jid, 'choice': ch, 'expect': q['total'] + 1})) and read_job(db, jid)['status'] == 'planned')
handle(db, {'id': jid, 'choice': ch, 'expect': q['total']}); drain(w)
j = read_job(db, jid); ts = j['tasks']
req = next(x for x in ai.texts if 'Segments to write' in x)
check('确认后的预估 = 页面报价', j['params']['est_usd'] == q['total'], f"{j['params']['est_usd']} {q['total']}")
check('按最新设置生成：Seedance 720p、两条、每条 10 秒、9:16、无声', j['status'] == 'done' and len(ts) == 2 and {t['tool'] for t in vid.tasks} == {'seedance'}
      and sum(t['duration'] for t in vid.tasks) == 20 and {t['resolution'] for t in vid.tasks} == {'720p'} and {t['ratio'] for t in vid.tasks} == {'9:16'}
      and not any(t['audio'] for t in vid.tasks) and not any(t.get('music') for t in ts), f"{j['status']} {[t.get('error') for t in ts]}")
check('导演提示词用的是最新分镜、风格、想法', all(x in req for x in ('改后的第一段', '改后的第二段', '水墨画风', '雪中散步')) and 'AI 写的分镜' not in req)
check('全程只看过一次图', looks(ai) == 1)

# 3 时长变长 / 换工具，多出来的段：自己写就用自己的，留空 AI 补写
db, vid, ai, w, jid = planned(duration=10)
q = Q(db, jid, tools=['veo'], duration=30)
check('报价指出多出来的段，并计入补写费', q['missing'] == ['tail1', 'tail2'] and q['fill_usd'] > 0, str(q['missing']))
check('自己写好其中一段，就只缺另一段', Q(db, jid, tools=['veo'], duration=30, beats={'tail1': '我自己写的续段'})['missing'] == ['tail2'])
n = len(ai.texts)
handle(db, {'id': jid, 'choice': dict(tools=['veo'], duration=30, beats={'0-1': '我改的开头', 'tail1': '我自己写的续段'})}); drain(w)
j = read_job(db, jid); fill = ai.texts[n]; beats = [s['beat'] for s in j['tasks'][0]['segs']]
check('AI 只补写缺的那段，已定的段原样不动', beats[0] == '我改的开头' and beats[2] == '我自己写的续段' and beats[3] == 'AI 写的分镜 tail2', str(beats))
check('补写时把已定的段给 AI 作上下文', '已经定下的段落' in fill and '我自己写的续段' in fill)
check('成片 30 秒的分段都提交了，没有重新看图', j['status'] == 'done' and sum(t['duration'] for t in vid.tasks) == 30 and looks(ai) == 1, f"{j['status']} {j['tasks'][0].get('error')}")

db, vid, ai, w, jid = planned(duration=10)
handle(db, {'id': jid, 'choice': dict(tools=['veo'], duration=30)}); ai.down = {'claude-fable-5-2', 'claude-opus-5-5'}; drain(w)
t = read_job(db, jid)['tasks'][0]
check('补写失败：停下来说明，不提交视频', t['status'] == 'failed' and '没有扣视频费' in t['error'] and vid.calls == [], t.get('error'))

# 4 按新想法重写分镜：不重新看图、不用重传照片；失败保留原分镜
db, vid, ai, w, jid = planned()
old = read_job(db, jid)['params']['storyboard']['beats']
handle(db, {'id': jid, 'op': 'rewrite', 'choice': dict(prompt='改成雪中散步', duration=30, tools=['veo'])})
check('重写时状态回到写分镜', read_job(db, jid)['status'] == 'plan_queued')
drain(w); j = read_job(db, jid); sb = j['params']['storyboard']
check('重写好后回到待确认，段落按最新时长和工具', j['status'] == 'planned' and j['prompt'] == '改成雪中散步' and len(sb['keys']) == 4 and set(sb['beats']) == set(sb['keys']), str(sb['keys']))
check('重写用的是新想法，没有重新看图', '改成雪中散步' in ai.texts[-1] and looks(ai) == 1 and 'rewrite' not in j['params'])
ai.down = {'claude-fable-5-2', 'claude-opus-5-5'}
handle(db, {'id': jid, 'op': 'rewrite', 'choice': dict(prompt='再改')}); drain(w); j = read_job(db, jid)
check('重写失败：原分镜还在，可以继续确认', j['status'] == 'planned' and j['params']['storyboard']['beats'] == sb['beats'] and '没重写成功' in j['error'], j['error'])
ai.down = set(); handle(db, {'id': jid, 'choice': {}}); drain(w)
check('重写之后照常生成（照片还在）', read_job(db, jid)['status'] == 'done')

# 5 音乐、skill 看完图后再换
db, vid, ai, w, jid = planned(sound='silent')
sk = lib.add_text(db, 'skill', '我的运镜', '只用缓慢推镜')
check('无声改成配乐：价格加上配乐费', round(Q(db, jid, sound='music')['total'] - Q(db, jid)['total'], 2) == 0.06)
check('不存在的音乐被拒', raises(lambda: Q(db, jid, sound='music', music_asset='nope'), LookupError))
out = handle(db, {'id': jid, 'choice': dict(skill_assets=[sk['id']], sound='music')})
check('后选的 skill 写进任务', out['params']['skill_assets'] == [{'id': sk['id'], 'name': '我的运镜'}] and out['params']['sound'] == 'music')
check('重复确认仍然被拦下', raises(lambda: handle(db, {'id': jid, 'choice': {}}), PermissionError))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

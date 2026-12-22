"""看图 + 分镜 + 确认 + 配乐 的端到端测试：本地 SQLite + 假 Blob + 假 Compass（对话 / 视频 / 配乐），不连外部服务。
运行：python3 tests/storyboard_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ['INTERNAL_HOST_SUFFIXES'] = 'corp-internal.example'
from _mvqueue import LocalDB                  # noqa: E402
from _plan import new_plan_job                 # noqa: E402
from _confirm import confirm                   # noqa: E402
from _job import read_job                      # noqa: E402
import worker                                 # noqa: E402
from planner import Planner, PlanError, find_audio  # noqa: E402
from pipeline import probe, ffmpeg_bin        # noqa: E402
from media_fixture import sample_mp4          # noqa: E402
from fakes import FakeCompassAI, FakeVideo   # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


class FakeBlob:
    def __init__(self): self.files = {}; self.deleted = []
    def put(self, pathname, data, ct, ttl_days=None):
        url = f'https://blob.test/{pathname}?ttl={ttl_days}'; self.files[url] = data; return url
    def delete(self, urls):
        for u in urls: self.files.pop(u, None); self.deleted.append(u)


def jpeg_url(color):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=600x800', '-frames:v', '1', str(f)], check=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()


PHOTOS = [jpeg_url(c) for c in ('red', 'green', 'blue')]


def setup(ai=None):
    db, blob, vid = LocalDB(':memory:'), FakeBlob(), FakeVideo()
    ai = ai or FakeCompassAI()
    get = lambda u: blob.files[u] if u in blob.files else sample_mp4(2, True)
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=get, submit=vid.submit, check=vid.check,
                      poll_s=0, check_s=0, log=lambda *a: None, planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
    return db, blob, vid, ai, w


def drain(w):
    w.tick()
    for _ in range(400):
        if not w.active: return
        time.sleep(0.05)


# 1 看图 → 选工具 → 分镜（不花视频的钱）
db, blob, vid, ai, w = setup()
job = new_plan_job({'prompt': '制作二十秒视频，我们三个在鸭川散步', 'images': PHOTOS, 'duration': 20}, db, blob)
check('提交分镜：状态 plan_queued，照片进 Blob', job['status'] == 'plan_queued' and len(blob.files) == 1)
check('默认 480p 试片；看分镜前给出价格区间（可灵 / Seedance）', job['params']['resolution'] == '480p' and job['params']['est_range'] == [2.74, 4.46], str(job['params']['est_range']))
from _plan import plan_estimate
check('1080p 时区间仍是可灵 / Veo', plan_estimate({'image_count': 3, 'duration': 20, 'resolution': '1080p', 'ratio': 'adaptive'}) == (4.46, 4.66))
drain(w)
j = read_job(db, job['id']); sb = j['params'].get('storyboard') or {}
check('分镜写好：状态 planned', j['status'] == 'planned', j['status'] + ' ' + str(j.get('error')))
check('有人物 → 推荐可灵，并给出理由', sb.get('tool') == 'kling' and '人物' in sb.get('reason', ''))
check('分镜键按照片对：0-1、1-2', sb.get('keys') == ['0-1', '1-2'] and set(sb['beats']) == {'0-1', '1-2'}, str(sb.get('keys')))
check('照片取走后云端删除，本机缓存保留到确认', blob.deleted and (w.cache_dir(j) / 'img01.jpg').exists())
check('分镜阶段没有提交任何视频', vid.calls == [])

check('待确认分镜保存三张预览', len(j['params'].get('photo_previews', [])) == 3)
for bad in [{'draft':'../x','index':0},{'draft':job['id'],'index':-1},{'draft':job['id'],'index':3}]:
    try:
        new_plan_job({'prompt':'test', 'images':[bad]}, db, blob)
        check('非法引用应拒绝', False)
    except ValueError:
        pass
copy_job = new_plan_job({'prompt':'重新看图','images':[{'draft':job['id'],'index':2},PHOTOS[1],{'draft':job['id'],'index':0}]}, db, blob)
copied = w.fetch_images(w.load(copy_job['id']))
check('换序并混用新照片时读取原图而非预览', copied == [base64.b64decode(u.split(',')[1]) for u in PHOTOS[::-1]])
db.q('DELETE FROM MyVideoJob WHERE id=?', [copy_job['id']])

# 2 改分镜 → 确认 → 生成（按分镜写提示词、无声生成、统一配乐）
out = confirm(db, job['id'], {'beats': {'1-2': '我改的：三人回头挥手'}})
check('确认后清除预览', 'photo_previews' not in out['params'])
check('确认后状态 queued，预估 = 可灵 20s + 配乐', out['status'] == 'queued' and out['params']['est_usd'] == 4.46, str(out['params']['est_usd']))
try:
    confirm(db, job['id'], {}); check('重复确认被拦截', False)
except PermissionError:
    check('重复确认被拦截（防双击重复扣费）', True)
drain(w)
j = read_job(db, job['id']); t = j['tasks'][0]
check('生成完成', j['status'] == 'done' and t['status'] == 'done', f"{j['status']} {t['status']} {t.get('error')} {t.get('warn')}")
req = next(x for x in ai.texts if 'Segments to write' in x)
check('AI 分镜和风格交给导演 skill 写提示词', 'AI 写的分镜 0-1' in req and '温暖胶片感' in req)
check('视频模型收到的是按 skill 写的英文提示词', all(c['prompt'].startswith('SCENE CONTEXT') for c in vid.calls))
check('我改写的分镜进了导演请求', '我改的：三人回头挥手' in req)
check('视频无声生成（audio=False）', all(c['audio'] is False for c in vid.calls))
check('成片配上了音乐', t.get('music') == 'ok' and probe(t['local'])['audio'], str(probe(t['local'])))
check('配乐后才发布（Blob 里是带音乐的成片）', t['video'].startswith('https://blob.test/myvideo/out/'))
check('生成结束后本机照片缓存删除', not w.cache_dir(j).exists())

# 3 风景照 → Veo；跳过分镜直接生成；配乐失败 → 给无声版并说明
db, blob, vid, ai, w = setup(FakeCompassAI(people=False, music_ok=False))
job = new_plan_job({'prompt': '红叶山寺', 'images': PHOTOS[:2], 'duration': 10, 'auto': True, 'resolution': '1080p'}, db, blob)
drain(w)
j = read_job(db, job['id']); t = j['tasks'][0] if j['tasks'] else {}
check('1080p 风景 → 推荐 Veo', j['params']['storyboard']['tool'] == 'veo')
check('跳过分镜：不用确认直接生成完成', j['status'] == 'done' and t.get('status') == 'done', f"{j['status']} {t.get('error')}")
check('Veo 10s = 图1→图2 6s + 续接 4s，续接段用续接分镜', [c['n_img'] for c in vid.calls] == [2, 1] and 'key "tail1"' in next(x for x in ai.texts if 'Segments to write' in x))
check('配乐失败 → 发布无声版并写明原因', not probe(t['local'])['audio'] and '配乐没生成成功' in (t.get('warn') or ''), t.get('warn'))

# 4 Compass 余额不足 → 分镜失败、说清楚、不花钱
db, blob, vid, ai, w = setup(FakeCompassAI(balance=False))
job = new_plan_job({'prompt': 'x', 'images': PHOTOS[:1], 'duration': 10}, db, blob)
drain(w)
j = read_job(db, job['id'])
check('余额不足：plan_failed + 中文说明', j['status'] == 'plan_failed' and '余额不足' in (j.get('error') or ''), j.get('error'))
check('余额不足：没有提交视频', vid.calls == [])

# 5 校验
db, blob, vid, ai, w = setup()
for bad, why in [({'prompt': ' ', 'images': PHOTOS}, '空想法'), ({'prompt': 'x', 'images': PHOTOS * 4}, '超过 9 张'),
                 ({'prompt': 'x', 'images': PHOTOS, 'duration': 60, 'resolution': '4k', 'count': 4, 'tools': ['veo', 'seedance'], 'auto': True}, '跳过分镜也查预算')]:
    try:
        new_plan_job(bad, db, blob); check('拒绝' + why, False)
    except ValueError:
        check('拒绝' + why, True)
check('find_audio 认得 Vertex 的 bytesBase64Encoded', find_audio({'predictions': [{'bytesBase64Encoded': base64.b64encode(b'x' * 200).decode()}]})[1] == 'wav')

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

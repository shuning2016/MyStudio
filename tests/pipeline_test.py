"""分段接力（pipeline.py + _core.segments）测试：假 Compass + ffmpeg 现场生成的真视频，不连任何外部服务。
运行：python3 tests/pipeline_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import os, subprocess, sys, tempfile
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _core                                     # noqa: E402
from pipeline import Pipeline, probe, ffmpeg_bin  # noqa: E402
from media_fixture import sample_mp4             # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def jpeg(color, size):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s={size}', '-frames:v', '1', str(f)], check=True)
        return f.read_bytes()


PHOTOS = [jpeg('red', '600x800'), jpeg('green', '600x800'), jpeg('blue', '600x800')]   # 竖图 3:4
WHO = {b: f'图{i + 1}' for i, b in enumerate(PHOTOS)}


class FakeCompass:
    def __init__(self, fail_seg=None, sizes=None):
        self.calls = []; self.n = 0; self.fail_seg = fail_seg; self.sizes = sizes or {}
    def submit(self, base, token, task, prompt, ratio_req, images):
        self.calls.append(dict(tool=task['tool'], seg=task['seg'], dur=task['duration'], audio=task['audio'],
                               imgs=[WHO.get(b, '上一段末帧') for b in images], prompt=prompt, ratio_req=ratio_req))
        if self.fail_seg is not None and task['seg'] == self.fail_seg:
            return None, '模拟拒绝', task['ratio']
        self.n += 1
        return f'tid{self.n}-{task["tool"]}-{task["seg"]}', None, task['ratio']
    def check(self, base, token, tool, tid):
        return {'status': 'done', 'video_url': f'fake://{tool}/{tid}', 'usd': 0.5}
    def get(self, url):
        tool = url.split('/')[2]
        return sample_mp4(2, True, self.sizes.get(tool, '320x240'))


def run(tools, n_photos, dur, ratio='3:4', audio=True, cp=None, out=None, tasks=None, images='default'):
    cp = cp or FakeCompass(); out = out or tempfile.mkdtemp()
    p = _core.plan({'tools': tools, 'image_count': n_photos, 'resolution': '1080p', 'duration': dur, 'ratio': ratio, 'audio': audio})
    tasks = tasks or _core.make_tasks(p)
    pipe = Pipeline(base='b', token='t', submit=cp.submit, check=cp.check, get=cp.get, outdir=out, cine=False,   # 这里只测拼接；后期在 cinema_test
                    publish=lambda t, local, src: 'local://' + Path(local).name, log=lambda *a: None, check_s=0, sleep=lambda s: None)
    imgs = PHOTOS[:n_photos] if images == 'default' else images
    pipe.run('J', tasks, '制作二十秒视频，三幅图转景自然', ratio, imgs, save=lambda: None, audio=audio, n_img=n_photos)
    return {t['tool']: t for t in tasks}, cp, out, p


# 1 规划：时长达标、照片全用上
for tool in ('seedance', 'kling', 'veo'):
    for n, d in ((3, 20), (1, 20), (0, 20), (2, 10), (4, 30)):
        segs = _core.segments(tool, n, d)
        used = {s['first'] for s in segs if isinstance(s['first'], int)} | {s['last'] for s in segs if s['last'] is not None}
        lo, hi = _core.TOOLS[tool]['dur']
        check(f'规划 {tool} {n} 张 {d}s：总时长达标、每张都用上、每段在支持范围内',
              sum(s['duration'] for s in segs) == d and used == set(range(n)) and all(lo <= s['duration'] <= hi for s in segs),
              ' · '.join(_core.seg_label(s) for s in segs))
check('提示词时长识别', (_core.prompt_duration('制作二十秒视频'), _core.prompt_duration('做 15s 的'), _core.prompt_duration('三幅图')) == (20, 15, None))
check('分段提示词去掉“二十秒”（防可灵自己拉长）', '二十秒' not in _core.strip_duration_words('制作二十秒视频，无声'))
check('无声时 Veo 预估减半', _core.plan({'tools': ['veo'], 'image_count': 1, 'resolution': '1080p', 'duration': 8, 'ratio': '16:9', 'audio': False})[0]['usd'] == 1.6)

# 2 三张图 20 秒，三个工具：每段的首尾帧、提示词、拼接
by, cp, out, _ = run(['seedance', 'kling', 'veo'], 3, 20)
veo = [c for c in cp.calls if c['tool'] == 'veo']
check('Veo：图1→图2、图2→图3、再接上一段末帧', [c['imgs'] for c in veo] == [['图1', '图2'], ['图2', '图3'], ['上一段末帧']], str([c['imgs'] for c in veo]))
check('Veo：三段 8+6+6=20 秒', [c['dur'] for c in veo] == [8, 6, 6])
kl = [c for c in cp.calls if c['tool'] == 'kling']
check('可灵：图1→图2、图2→图3 各 10 秒', [(c['imgs'], c['dur']) for c in kl] == [(['图1', '图2'], 10), (['图2', '图3'], 10)])
check('分段提示词带“第 i 段”且不含“二十秒”', all('分段说明' in c['prompt'] and '二十秒' not in c['prompt'] for c in cp.calls))
check('三个工具都完成并拼成一条', all(t['status'] == 'done' for t in by.values()), str({k: (t['status'], t.get('error')) for k, t in by.items()}))
check('Veo 成片 = 3 段拼接（假片段每段 2 秒，两个接缝各溶接 0.25 秒 → 5.5 秒）', abs(by['veo']['actual_duration'] - 5.5) < 0.3, str(by['veo']['actual_duration']))
check('费用按段相加', by['veo']['usd_actual'] == 1.5 and by['kling']['usd_actual'] == 1.0)
check('拼完保留分段文件（以后单段重做要用）', sorted(f.name for f in Path(out).glob('*.mp4')) == ['J_kling_1.mp4', 'J_kling_1_seg1.mp4', 'J_kling_1_seg2.mp4', 'J_seedance_1.mp4',
      'J_seedance_1_seg1.mp4', 'J_seedance_1_seg2.mp4', 'J_veo_1.mp4', 'J_veo_1_seg1.mp4', 'J_veo_1_seg2.mp4', 'J_veo_1_seg3.mp4'],
      str(sorted(f.name for f in Path(out).glob('*.mp4'))))

# 3 无声：提交时关声音，成片没有音轨
by, cp, out, _ = run(['kling', 'veo'], 2, 8, audio=False)
check('无声：提交参数 audio=False', all(c['audio'] is False for c in cp.calls))
check('无声：单段成片也去掉音轨', not probe(by['kling']['local'])['audio'] and not probe(by['veo']['local'])['audio'])

# 4 中途失败：后面的段不再提交（不再花钱）
by, cp, out, _ = run(['veo'], 3, 20, cp=FakeCompass(fail_seg=1))
check('第 2 段失败 → 第 3 段不提交', [c['seg'] for c in cp.calls] == [0, 1], str([c['seg'] for c in cp.calls]))
check('失败说明带段号和已计费提示', by['veo']['status'] == 'failed' and '第 2/3 段' in by['veo']['error'] and '已计费' in by['veo']['error'], by['veo'].get('error'))

# 5 重启：提交中断（无 ID）的段标 unknown 不重提；已有 ID 的继续查
p = _core.plan({'tools': ['kling'], 'image_count': 3, 'resolution': '1080p', 'duration': 20, 'ratio': '3:4'})
tasks = _core.make_tasks(p)
tasks[0]['segs'][0].update(status='running', task_id='old-1'); tasks[0]['segs'][1].update(status='submitting')
by, cp, out, _ = run(['kling'], 3, 20, tasks=tasks, images=None)
check('重启：没有任何重新提交', cp.calls == [], str(cp.calls))
check('重启：结果 unknown 并说明', by['kling']['status'] == 'unknown' and '不再重提' in by['kling']['error'], by['kling'].get('error'))

# 6 自适应比例：多段时按第 1 张照片定死（3:4），各段画幅一致
by, cp, out, _ = run(['kling', 'seedance'], 3, 20, ratio='adaptive')
check('自适应多段 → 统一按 3:4 提交', all(c['ratio_req'] == '3:4' for c in cp.calls) and by['seedance']['ratio'] == '3:4',
      str({c['ratio_req'] for c in cp.calls}))

# 7 各段尺寸不同也能拼（缩放补边到第一段尺寸）
cp = FakeCompass(); seq = iter(['320x240', '640x360'])
cp.get = lambda url, _s=seq: sample_mp4(2, True, next(_s, '320x240'))
by, cp, out, _ = run(['kling'], 3, 20, cp=cp)
info = probe(by['kling']['local'])
check('尺寸不同的两段拼成 320x240、4 秒', (info['w'], info['h']) == (320, 240) and abs(info['dur'] - 4) < 0.3, str(info))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

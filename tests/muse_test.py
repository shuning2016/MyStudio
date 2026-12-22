"""Muse Video 2：只收首帧、只有 720p。规划、提交内容、分段生成、重做都按这个来。假服务，不花钱。
运行：python3 tests/muse_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import os, sys, types, tempfile
from pathlib import Path
from unittest import mock
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _core, _compass, _redo, planner, skillbook     # noqa: E402
import segredo                                        # noqa: E402

# 借用 pipeline_test 里的假 Compass 和假照片（只取定义，不跑它的用例）
pt = types.SimpleNamespace(); _src = (Path(ROOT) / 'tests' / 'pipeline_test.py').read_text(encoding='utf-8').split('# 1 规划')[0]
_ns = {'__file__': __file__}; exec(_src, _ns); pt.__dict__.update(_ns)

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)

def plan(tools, n, dur=10, **k):
    return _core.plan(dict(dict(tools=tools, image_count=n, resolution='480p', duration=dur, ratio='adaptive', sound='music'), **k))

# 1 规划
for n in range(0, 10):
    for d in (3, 10, 20, 31, 60):
        s = _core.segments('muse', n, d)
        good = ([x['first'] for x in s if x['first'] != 'prev'] == (list(range(n)) or [None]) and all(x['last'] is None and 4 <= x['duration'] <= 30 for x in s)
                and sum(x['duration'] for x in s) >= d and len(set(_core.seg_keys(s))) == len(s))
        if not good: check(f'{n} 张 {d} 秒', False, s)
check('0–9 张照片、3–60 秒：每张都开一段，每段 4–30 秒', ok)
check('其他模型的分段没变', [(x['first'], x['last']) for x in _core.segments('kling', 3, 10)] == [(0, 1), (1, 2)])
with mock.patch('_core.time.time', return_value=_core.MUSE_FULL_PRICE_AT - 1):
    p = plan(['muse'], 1)[0]
    check('10 秒 $0.40（和实际账单一致），固定 720p', p['usd'] == .4 and p['resolution'] == '720p', p)
with mock.patch('_core.time.time', return_value=_core.MUSE_FULL_PRICE_AT):
    check('五折结束后自动按 $0.80 报价', plan(['muse'], 1)[0]['usd'] == .8)
check('两张照片：说明是直接切换', any('直接切换' in x for x in plan(['muse'], 2)[0]['notes']))
check('四家并列：各出一条', [t['tool'] for t in _core.make_tasks(plan(['seedance', 'kling', 'veo', 'muse'], 2))] == ['seedance', 'kling', 'veo', 'muse'])
check('自动推荐不受影响', _core.recommend_tool([dict(people=True)])[0] == 'kling' and _core.recommend_tool([])[0] == 'seedance')
wide = [dict(w=1600, h=900, heads=[[.02, .3, .1, .5], [.9, .3, .98, .5]], main=None)]
check('自适应比例：选不切掉人的', plan(['muse'], 1, photos=wide)[0]['ratio'] == '16:9')

# 2 发给 Compass 的内容：写错字段会照样建任务扣钱，所以逐字段核对
def send(imgs, ratio_req, ratio='adaptive'):
    r = mock.Mock(status_code=200, text='', json=lambda: {'id': 'task_fal_1'})
    with mock.patch('_compass.requests.post', return_value=r) as post:
        out = _compass.submit('http://x', 'k', dict(tool='muse', resolution='720p', duration=7, ratio=ratio, audio=False), 'P', ratio_req, imgs)
    assert post.call_count == 1
    return out, post.call_args[0][0], post.call_args[1]['json']
ph = pt.PHOTOS[0]
o, u, b = send([ph], '9:16')
check('图生视频：字段正好是接口收的这几个', u.endswith('/contents/generations/tasks') and set(b) == {'model', 'prompt', 'image_url', 'duration', 'aspect_ratio'}
      and b['model'] == 'meta/muse-video-2/image-to-video' and b['duration'] == 7 and b['aspect_ratio'] == '9:16' and o == ('task_fal_1', None, '9:16'), b.keys())
import base64
w, h = _compass.image_size(base64.b64decode(b['image_url'].split(',')[1])); check('照片先裁成要的比例', abs(w / h - 9 / 16) < .01, (w, h))
check('自适应：用最接近照片的比例', send([ph], 'adaptive')[2]['aspect_ratio'] == '3:4')
check('万一给了两张也只发首帧', 'image_url' in send([ph, ph], '3:4')[2])
o, u, b = send([], 'adaptive', '16:9')
check('没有照片：用文生视频', b == dict(model='meta/muse-video-2/text-to-video', prompt='P', duration=7, aspect_ratio='16:9'), b)
done = mock.Mock(status_code=200, json=lambda: {'status': 'completed', 'price_cost': .4, 'output': {'video_url': 'https://in/x'}, 'raw_response': {'video': {'url': 'https://v3b.fal.media/a.mp4'}}})
with mock.patch('_compass.requests.get', return_value=done):
    r = _compass.check('http://x', 'k', 'muse', 'task_fal_1'); check('查询：拿公网链接和实际花费', r['status'] == 'done' and 'fal.media' in r['video_url'] and r['usd'] == .4, r)

# 3 真的走一遍分段生成（假 Compass + 真 ffmpeg）
ts, cp, out, _ = pt.run(['muse'], 3, 15, audio=False); t = ts['muse']
check('3 张照片：三段各从自己的照片开始，拼成一条无声成片', t['status'] == 'done' and [c['imgs'] for c in cp.calls] == [['图1'], ['图2'], ['图3']]
      and not pt.probe(t['local'])['audio'], (t['status'], t.get('error'), cp.calls))
ts, cp, out1, _ = pt.run(['muse'], 1, 40, audio=False)
check('1 张照片 40 秒：第二段接着第一段的最后一帧', [c['imgs'] for c in cp.calls] == [['图1'], ['上一段末帧']], cp.calls)
ts, cp, _, _ = pt.run(['muse'], 1, 5, audio=False); check('只有一段也会去掉 Muse 自带的声音', not pt.probe(ts['muse']['local'])['audio'])

# 4 重做
for i, s in enumerate(t['segs']): (Path(out) / f'J_photo{i + 1}.jpg').write_bytes(pt.PHOTOS[i])
_redo.ensure_takes(t); job = dict(id='J', tasks=[t], params={})
q = _redo.quote(job, dict(n=0, seg=1, mode='muse'), 30); check('重做报价：提醒接缝', q['res'] == '720p' and any('接缝' in x for x in q['notes']), q)
check('重做最后一段：没有接缝提醒', not any('接缝' in x for x in _redo.quote(job, dict(n=0, seg=2, mode='muse'), 30)['notes']))
hi = dict(t, resolution='1080p'); check('1080p 成片：提醒会变成 720p', any('720p' in x for x in _redo.quote(dict(job, tasks=[hi]), dict(n=0, seg=0, mode='muse'), 30)['notes']))
R = segredo.SegRedo.__new__(segredo.SegRedo) if hasattr(segredo, 'SegRedo') else next(v for v in vars(segredo).values() if isinstance(v, type) and hasattr(v, '_anchors')).__new__(next(v for v in vars(segredo).values() if isinstance(v, type) and hasattr(v, '_anchors')))
R.out = Path(out); R.jid = 'J'
a = R._anchors(t, 1, None, (), [1], 'muse'); check('只重做第 2 段：仍从照片 2 开始，不给末帧', a[0] == pt.PHOTOS[1] and a[1] is None and a[2:] == (True, True))
a = R._anchors(t, 1, None, (), [1], 'kling'); check('换可灵重做第 2 段：从照片 2 开始，落到第 3 段开头', a[0] == pt.PHOTOS[1] and a[1])
(Path(out) / 'J_photo2.jpg').unlink(); a = R._anchors(t, 1, None, (), [1], 'muse'); check('照片过期：用这一段原来的开头画面', a[0] and a[0] != pt.PHOTOS[1])
kt = pt.run(['kling'], 3, 10, audio=False)[0]['kling']; _redo.ensure_takes(kt); a = R._anchors(kt, 1, None, (), [1], 'kling')
check('可灵原来的接法没变：从上一段末帧接', a[0] == segredo.last_frame(kt['segs'][0]['local']))

# 4b 连拍合成一个镜头（2026-12-19 富士山渔港：6 张连拍各开一段 → 满屏跳切）
s = _core.segments('muse', 6, 10, [1] * 6)
check('6 张同一场面、10 秒：一个 10 秒的连续镜头，时长也对', [(x['first'], x.get('upto'), x['duration']) for x in s] == [(0, 5, 10)] and _core.seg_keys(s) == ['0to5'])
s = _core.segments('muse', 6, 45, [1] * 6)
check('超过 30 秒：接着上一段末帧续拍，不从照片重开', [(x['first'], x['duration']) for x in s] == [(0, 30), ('prev', 15)])
s = _core.segments('muse', 6, 24, [1, 1, 2, 2, 2, 3])
check('三个场面：只切两刀，时长按张数分', [(x['first'], x.get('upto'), x['duration']) for x in s] == [(0, 1, 8), (2, 4, 12), (5, None, 4)])
check('没有场面编号（旧任务）：照旧', len(_core.segments('muse', 6, 10)) == 6)
check('可灵不受影响', _core.segments('kling', 6, 10, [1] * 6) == _core.segments('kling', 6, 10))
ph6 = [dict(scene=1, caption=f'图{i}') for i in range(6)]
p = plan(['muse'], 6, photos=ph6)[0]; check('报价按一个镜头算', p['duration'] == 10 and p['usd'] <= .8 and '图1…图6 一个镜头' in ' '.join(p['notes']) or len(p['segs']) == 1, p['notes'])
r = _core.resolve_plan(dict(duration=10, n_images=6, tools=['muse'], storyboard=dict(photos=ph6, tool='kling', beats={})), {'beats': {'0to5': '小船驶出'}})
check('分镜文字能改、能存', r['storyboard']['beats'].get('0to5') == '小船驶出' and r['keys'] == ['0to5'] and not r['missing'])
check('分镜卡说明', planner.key_desc('0to5').startswith('一个连续镜头'))
seen2 = []; P2 = planner.Planner('b', 't', claude_key='x')
P2.chat = lambda c, **k: (seen2.append(c[1]['text']), '{"prompts": {"0to5": "x"}}')[1]
P2.compile('想法', dict(photos=[dict(i=i + 1) for i in range(6)]), 'muse', [dict(s[0], key='0to5', beat='b') for s in [_core.segments('muse', 6, 10, [1] * 6)]], [b'x'], 'music') if False else None
import json as _j
segs1 = [dict(_core.segments('muse', 6, 10, [1] * 6)[0], key='0to5', beat='b')]
try:
    P2.compile('想法', dict(photos=[dict(i=i + 1) for i in range(6)]), 'muse', segs1, [], 'music')
except Exception:
    pass
check('导演提示词里写明是一个连续镜头、不切（正面说法，2026-12-22）', seen2 and 'ONE CONTINUOUS TAKE covering images 1–6' in seen2[0] and 'One unbroken take at one shot size' in seen2[0] and 'No cut' not in seen2[0])

# 4c 换场面的接缝硬切，连着的接缝才溶接（溶接两个不同画面会叠出残影）
from pipeline import cut_seams, stitch, frames_every
check('哪些接缝是真换镜头', cut_seams([dict(first=0, last=None), dict(first=2, last=None), dict(first='prev', last=None)]) == [True, False]
      and cut_seams([dict(first=0, last=1), dict(first=1, last=2)]) == [False])
td = Path(tempfile.mkdtemp()); a, b = td / 'a.mp4', td / 'b.mp4'
for f, c in ((a, 'red'), (b, 'blue')):
    __import__('subprocess').run([pt.ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={c}:s=160x120:d=2:r=24', '-f', 'lavfi', '-i', 'sine=d=2', '-shortest', '-pix_fmt', 'yuv420p', str(f)], check=True)
hard, soft = td / 'h.mp4', td / 's.mp4'
stitch([a, b], hard, cuts=[True]); stitch([a, b], soft, cuts=[False])
dh, ds = pt.probe(hard)['dur'], pt.probe(soft)['dur']
check('硬切不重叠：比溶接正好多 0.25 秒', abs(dh - ds - .25) < .06, (dh, ds))

# 5 分镜和提示词
segs, keys, desc = planner.layout('kling', ['kling', 'muse'], 3, 15)
check('和可灵一起选：两种剪法的段落都有，说明分得清', keys[:2] == ['0-1', '1-2'] and '0-None' in keys and desc['2-None'].startswith('Muse 版') and 'Muse' not in desc['0-1'], desc)
check('一张照片时说明不变', planner.key_desc('0-None') == '从图片1的画面开始')
P = planner.Planner('b', 't', claude_key='x'); seen = []
P.chat = lambda c, **k: (seen.append(c[0]['text']), __import__('json').dumps(dict(beats={k: '走' for k in keys})))[1]
info = dict(photos=[dict(i=i + 1) for i in range(3)], style='')
P.write_beats('想法', dict(info), [(k, desc[k]) for k in keys]); P.write_beats('想法', dict(info), [('0-1', desc['0-1']), ('1-2', desc['1-2'])])
check('两种剪法都在时告诉 AI 是各自成片；只有可灵时不提', '另一种剪法' in seen[0] and 'Muse' not in seen[1])
check('字数上限：改写 ≥ 生成', _redo.PROMPT_MAX['muse'] >= skillbook.BUDGET['muse'] + skillbook.REVISE_SLACK and 'muse' in skillbook.MODEL_NOTE and 'muse' in skillbook.REVISE_MAX)
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

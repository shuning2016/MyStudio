"""分镜与分镜图（2026-12-22 审计后的 8 项）：配角、情节核对、按节拍定镜头、首帧图查动作中途/排成一排、检查能拦、站位连贯、
不收尾帧的模型不画结束画面、台词时刻 line_at。全部用假模型，不连外部服务。运行：python3 tests/storyboard_plot_test.py"""
import base64, copy, json, os, sys
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import anime_test as T                            # noqa: E402  复用假接口（导入时会先跑一遍它自己的检查）
import animator                                   # noqa: E402
import _anime                                     # noqa: E402
from _anime import clean, draw_usd, fit, notes_for, open_problems, wants_ends   # noqa: E402
from _job import read_job                          # noqa: E402
from fakes import Resp                            # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


DOGFIGHT = {'title': '西花吵架', 'style': '暖光', 'music_zh': '轻快', 'music': 'x', 'props': '', 'cast': [{'name': '小明', 'outfit': ''}, {'name': '阿花', 'outfit': ''}],
            'locs': [{'id': 'L1', 'name': '楼下', 'desc': '小区楼下的草地，光从左边来'}],
            'beats': ['阿花在草地上闻来闻去', '小明叫阿花回家'],
            'shots': [{'sec': 5, 'loc': 'L1', 'who': ['阿花'], 'frame': '阿花低头闻草', 'action': '阿花往前小跑', 'cam': '全景', 'line': ''},
                      {'sec': 5, 'loc': 'L1', 'who': ['小明', '阿花'], 'frame': '小明蹲下招手', 'action': '阿花跑回小明身边', 'cam': '中景', 'line': '小明：回家啦', 'end': '阿花坐在小明脚边'},
                      {'sec': 5, 'loc': 'L1', 'who': ['小明'], 'frame': '小明抱着阿花', 'action': '小明站起来往回走', 'cam': '远景', 'line': ''}]}
FIXED = copy.deepcopy(DOGFIGHT)
FIXED['beats'] = ['阿花遇到一只柴犬', '两只狗互相大叫', '小明把阿花抱走']
FIXED['shots'][0].update(frame='阿花和一只棕色柴犬隔着草地对峙', action='两只狗同时往前冲一步，互相大叫', extras=['一只棕色柴犬'])
FIXED['shots'][1]['line_at'] = 2.5


class AI(T.AI):
    """写分镜：第一版漏了「另一只狗」，带着漏掉的情节重写后补上。情节核对：分镜里有柴犬才算演出来。"""
    def __init__(self):
        super().__init__(); self.writes = []; self.plots = []; self.checks = []; self.compares = []; self.found = []; self.bad = []; self.always_miss = False; self.plot_bad = False; self.check_down = False
    def post(self, url, headers=None, json=None, timeout=None):
        J = __import__('json'); parts = [c for m in (json or {}).get('messages', []) if isinstance(m['content'], list) for c in m['content']]; text = '\n'.join(c.get('text', '') for c in parts)
        out = None
        if '编剧兼分镜师' in text:
            self.writes.append(text); out = FIXED if ('漏掉' in text and not self.always_miss) else DOGFIGHT
        elif '情节核对' in text:
            self.plots.append(text)
            out = 'x' if self.plot_bad else {'elements': [{'who': '阿花', 'does': '吵架互叫', 'to': '别的狗', 'ok': '柴犬' in text.split('【分镜】')[-1], 'shots': [1]},
                                                         {'who': '小明', 'does': '把阿花带回家', 'to': '', 'ok': True, 'shots': [2, 3]}]}
        elif '只找【前后不一致】' in text:
            self.compares.append(text); out = {'issues': self.found.pop(0) if self.found else []}
        elif '核对一张动画分镜图' in text:
            self.checks.append(text)
            if self.check_down:
                return Resp(200, {'content': [{'type': 'text', 'text': '看不清'}], 'stop_reason': 'end_turn', 'usage': {'input_tokens': 1, 'output_tokens': 1}})
            out = {'problems': self.bad.pop(0) if self.bad else []}
        if out is None:
            return super().post(url, headers, json, timeout)
        return Resp(200, {'content': [{'type': 'text', 'text': out if isinstance(out, str) else J.dumps(out, ensure_ascii=False)}], 'stop_reason': 'end_turn', 'usage': {'input_tokens': 1, 'output_tokens': 1}})


db, me, blob, vid, _, w, L = T.setup(); ai = AI(); w.anime.post = ai.post; w.planner.post = ai.post; animator.PARALLEL = 1
A, drain, raises = T.A, T.drain, T.raises
text_of = lambda parts: '\n'.join(x.get('text', '') for x in parts)
r = T.roster(me, 'C')

# ---------- 2 情节核对 + 3 节拍 ----------
j = A(me, op='new', story='阿花和别的狗吵架互叫，小明把它抱回家', duration=15); jid = j['id']; drain(w); j = read_job(me, jid); sb = j['params']['storyboard']
ask = ai.writes[0]
check('写分镜：先列节拍、用户情节优先，不再硬套「起因升级转折反转」', all(x in ask for x in ('beats', '用户的情节优先', 'extras', 'line_at')) and '起因、误会或升级、转折、结尾一个小反转' not in ask, ask[:200])
check('写分镜：每镜 3–6 秒，镜头数按节拍', '3–6 秒' in ask and '按节拍' in ask)
check('情节核对漏了 → 带着漏掉的情节重写一次', j['status'] == 'planned' and len(ai.writes) == 2 and '阿花对别的狗：吵架互叫' in ai.writes[1] and len(ai.plots) == 2, str(j.get('error')))
check('重写后补上了：配角柴犬进了分镜，没有漏项', sb['shots'][0]['extras'] == ['一只棕色柴犬'] and sb['plot_missing'] == [] and len(sb['plot']) == 2 and sb['beats'][1] == '两只狗互相大叫', str(sb.get('plot_missing')))
check('第二次核对用同一份要素清单', '不要改这份清单' in ai.plots[1] and '吵架互叫' in ai.plots[1] and '别的狗' in ai.plots[1])
check('总时长等于用户选的时长', sum(s['sec'] for s in sb['shots']) == 15, str([s['sec'] for s in sb['shots']]))

ai.always_miss = True; n = len(ai.writes)
j2 = A(me, op='new', story='阿花和别的狗吵架互叫', duration=15); drain(w); sb2 = read_job(me, j2['id'])['params']['storyboard']
check('重写一次还漏：只重写 1 次，分镜页提示漏掉的情节', len(ai.writes) == n + 2 and sb2['plot_missing'] == ['阿花对别的狗：吵架互叫'])
ai.always_miss = False; ai.plot_bad = True; n = len(ai.writes)
j3 = A(me, op='new', story='阿花和别的狗吵架互叫', duration=15); drain(w); sb3 = read_job(me, j3['id'])['params']['storyboard']
check('情节核对没做成：不重写，提醒自己对一下', len(ai.writes) == n + 1 and any('情节核对没做成' in x for x in sb3['warns']) and sb3['plot_missing'] == [])
ai.plot_bad = False
check('页面改过的分镜再过 clean：情节核对结果、节拍留着', clean(sb, r)['plot'] == sb['plot'] and clean(sb, r)['beats'] == sb['beats'])

secs, need = fit([dict(sec=8, line=''), dict(sec=8, line=''), dict(sec=8, line='')], 15)
check('秒数按比例压到用户选的时长，每镜不少于 3 秒', sum(secs) == 15 and min(secs) >= 3 and need is None, str(secs))
secs, need = fit([dict(sec=4, line='')] * 8, 15)
check('情节太多放不下：不删镜头，提示建议加到多少秒', len(secs) == 8 and need and need >= 24 and need % 5 == 0, f'{secs} {need}')
secs, need = fit([dict(sec=4, line=''), dict(sec=4, line='')], 30)
check('镜头少：尽量拉长（每镜最多 10 秒）', sum(secs) == 20 and need is None, str(secs))
check('超过一镜上限的秒数不会超过 10', max(fit([dict(sec=4, line='')], 30)[0]) <= 10)
c = clean(dict(sb, need_sec=25), r)
check('放不下时分镜页提示「建议加到 N 秒」', c['need_sec'] == 25)

ask = []; keep = w.anime.planner.chat; w.anime.planner.chat = lambda c, **k: ask.append(c[0]['text']) or json.dumps(DOGFIGHT, ensure_ascii=False)
w.anime._draft(dict(id='x', prompt='阿花和别的狗吵架', params=dict(duration=15, ratio='16:9', style_key='C', who=['阿花'], roster=r))); w.anime.planner.chat = keep
check('用户点选了角色，也不压掉素材库以外的配角', '素材库以外的人和动物不受这条限制' in ask[0])
kd, kp = w.anime._draft, w.anime._plot
def once(job, missing=()):
    if missing: raise animator.PlanError('模拟重写失败')
    return clean(DOGFIGHT, r)
w.anime._draft = once; w.anime._plot = lambda job, s, given=None: ([dict(who='阿花', does='吵架', to='别的狗', ok=False, shots=[])], ['阿花对别的狗：吵架'])
got = w.anime.write(dict(id='x', prompt='x', params=dict(duration=15, roster=r)))
check('重写失败：保住第一版，照样提示漏项', len(got['shots']) == 3 and got['plot_missing'] == ['阿花对别的狗：吵架'])
long_ = clean(dict(DOGFIGHT, shots=[dict(DOGFIGHT['shots'][0]) for _ in range(10)]), r); w.anime._draft = lambda job, missing=(): long_
got = w.anime.write(dict(id='x', prompt='x', params=dict(duration=15, roster=r))); w.anime._draft, w.anime._plot = kd, kp
check('10 个镜头塞不进 15 秒：一个不删，建议 30 秒', len(got['shots']) == 10 and got.get('need_sec') == 30)

# ---------- 8 台词时刻 ----------
s1 = sb['shots'][1]
check('台词带说话时刻 line_at（秒）', s1['line_at'] == 2.5 and 'line_at' not in sb['shots'][0])
c = clean(dict(sb, shots=[dict(s1, line_at=None), dict(s1, line_at=99), dict(s1, line='小明：好', line_at=-3)]), r)
a, b, d = c['shots']
check('没写就按默认放在动作之后；太晚往前挪到能说完；负数归零', 0.5 <= a['line_at'] <= a['sec'] - 1 and b['line_at'] <= b['sec'] - 4 / 4.5 and d['line_at'] == 0, f"{a['line_at']} {b['line_at']} {d['line_at']}")

# ---------- 1 配角 ----------
c = clean(dict(sb, shots=[dict(sb['shots'][0], extras=['一只棕色柴犬', '', '路人' * 30, 'a', 'b', 'c'])]), r)
check('配角：去掉空的、截短、最多 3 个', c['shots'][0]['extras'] == ['一只棕色柴犬', ('路人' * 30)[:30], 'a'])
check('没有配角的镜头是空数组', sb['shots'][2]['extras'] == [])

# ---------- 画图 ----------
cost = draw_usd(len(sb['shots']) + 1, 1)
ai.bad = [['阿花站得笔直，没在冲'], [], [], [], []]
A(me, op='draw', id=jid, storyboard=sb, expect=cost); drain(w); j = read_job(me, jid); p = j['params']
refs = [text_of(x) for x in ai.refs]
f0 = [x for x in refs if 'OPENING FRAME of shot 1;' in x]
check('配角写进人数和出图提示词', f0 and 'exactly 2 in the frame' in f0[0] and '一只棕色柴犬' in f0[0] and 'NOT in the reference images' in f0[0], f0[0][:600] if f0 else '')
check('检查放行配角、查动作中途和排成一排', '一只棕色柴犬' in ai.checks[0] and '动作中途' in ai.checks[0] and '排成一排' in ai.checks[0])
check('首帧有硬伤：在刚画的图上改一次（不是从头再画）', 'PREVIOUS VERSION, edit' in refs[2] and '阿花站得笔直' in refs[2] and len(p['frames'][0]['v']) == 2 and p['frames'][0]['pick'] == 1)
parts1 = next(x for x in ai.refs if 'OPENING FRAME of shot 2;' in text_of(x))
check('画第 2 镜时带上第 1 镜的图当参考（站位、朝向）', 'PREVIOUS SHOT' in text_of(parts1) and 'PREVIOUS SHOT' not in f0[0])
k1 = [i for i, x in enumerate(refs) if 'OPENING FRAME of shot 2;' in x][0]; ke = [i for i, x in enumerate(refs) if 'CLOSING FRAME of shot 2' in x][0]; k2 = [i for i, x in enumerate(refs) if 'OPENING FRAME of shot 3;' in x][0]
check('按顺序画：第 2 镜 → 它的结束画面 → 第 3 镜（第 3 镜参考第 2 镜的结束画面）', k1 < ke < k2 and 'PREVIOUS SHOT' in refs[k2] and 'it ended' in refs[k2].split('PREVIOUS SHOT')[1][:200], refs[k2][-600:])
check('合照只定身高，明确不照它排成一排', 'not a row' in refs[k1] or 'NOT copy its arrangement' in refs[k1])
check('前后对比：查相邻两镜的左右站位和姿势', ai.compares and '左右' in ai.compares[0] and '机位不同造成的左右、远近变化不算' not in ai.compares[0])

# ---------- 4 多人：每个人都给脸，图片张数有上限 ----------
names = dict(L.names); chars = {}
for k in range(6):
    a_, f_ = f'F{k}', f'Fc{k}'; L.names[a_] = f'人{k}_C_正面'; L.names[f_] = f'人{k}_C_脸部特写'; chars[f'人{k}'] = dict(front=a_, face=f_, outfits={})
fake = dict(id='x', params=dict(style_key='C', ratio='16:9', roster=dict(chars=chars, lineup='F0', notes='人1：戴圆眼镜，\n  镜框是红色的。\n人5：短发。\n身高：人0 最高。'),
                                plates={'L1': dict(v=[dict(local=p['plates']['L1']['v'][0]['local'])], pick=0)} | {x: dict(v=[dict(local=p['frames'][0]['v'][0]['local'])], pick=0) for x in ('P1', 'P2', 'P3')},
                                storyboard=dict(style='暖', props='', cast=[], items=[dict(id=f'P{n}', name=f'道具{n}', desc='x') for n in (1, 2, 3)],
                                                shots=[dict(who=list(chars), extras=[], frame='大家围着道具1道具2道具3', action='一起跳', cam='全景', loc='L1', sec=5, items=['道具1', '道具2', '道具3'], end='')])))
parts = w.anime._shot_parts(fake, 0, [], prev=Path(p['frames'][0]['v'][0]['local']).read_bytes())
imgs = sum(1 for x in parts if 'inlineData' in x); t = text_of(parts)
check('6 个人也每人有脸部参考（超过张数上限时拼成一张头像图）', imgs <= animator.MAX_REFS and ('FACES' in t or t.count('face from the front') == 6), f'{imgs} 张')
check('脸部拼图按顺序写明是谁', 'FACES' not in t or all(f'人{k}' in t.split('FACES')[1][:200] for k in range(6)))
check('固定特征按段落给：续行也带上，没出场的不给', '镜框是红色的' in notes_for('人1：戴圆眼镜，\n  镜框是红色的。\n人5：短发。\n身高：x', ['人1'], ['人1', '人5']) and '短发' not in notes_for('人1：戴圆眼镜，\n  镜框是红色的。\n人5：短发。\n身高：x', ['人1'], ['人1', '人5']) and '身高' in notes_for('人1：x\n身高：x', ['人1'], ['人1']))
L.names.clear(); L.names.update(names)

# ---------- 5 检查没做成也算一处问题；花视频钱之前拦下来 ----------
ai.check_down = True; n = ai.img_calls
A(me, op='redraw', id=jid, items=[dict(i=2, note='小明再高一点')]); drain(w); v = read_job(me, jid)['params']['frames'][2]['v'][-1]; ai.check_down = False
check('检查出错：记成一处问题（提醒），不当通过，也不白白重画', v.get('unchecked') and v['problems'] == [animator.NOCHECK] and ai.img_calls == n + 1)
probs = open_problems(read_job(me, jid)['params'])
check('列出所有还在用的图上的问题', any(x.startswith('第 3 镜') and animator.NOCHECK in x for x in probs), str(probs))
q = A(me, op='quote', id=jid, tool='kling')
check('报价时带上还没解决的问题，页面好列出来', q['problems'] == probs)
check('有问题：make 拦下来，说清楚是哪几张', raises(lambda: A(me, op='make', id=jid, tool='kling', expect=q['usd']), ValueError, '第 3 镜'))
check('单镜试拍只看这一镜的问题', A(me, op='quote', id=jid, tool='kling', only=0)['problems'] == [])

# ---------- 6 前后对比查出来的：自动在原图上改一次，再对比一次 ----------
ai.found = [[{'shot': 3, 'end': False, 'problem': '小明在上一镜结尾站在左边，这里跑到右边'}], []]; n = ai.img_calls; nc = len(ai.compares)
A(me, op='redraw', id=jid, items=[dict(i=1, note='阿花尾巴翘起来')]); drain(w); p = read_job(me, jid)['params']
f2 = p['frames'][2]
check('对比有硬伤：带着问题在原图上改一次，再对比一次', len(ai.compares) == nc + 2 and 'PREVIOUS VERSION, edit' in text_of(ai.refs[-1]) and '跑到右边' in text_of(ai.refs[-1]) and f2['pick'] == len(f2['v']) - 1, f'{ai.img_calls - n}')
check('改站位时给模型看上一镜', 'PREVIOUS SHOT' in text_of(ai.refs[-1]))
check('改好后问题清掉', not [x for x in f2['v'][f2['pick']]['problems'] if x.startswith(animator.CROSS)])
ai.found = [[{'shot': 3, 'end': False, 'problem': '还是不对'}], [{'shot': 3, 'end': False, 'problem': '还是不对'}]]
A(me, op='redraw', id=jid, items=[dict(i=0, note='x')]); drain(w); p = read_job(me, jid)['params']
check('改一次还不对：留在那张图上，make 前列出来', any('还是不对' in x for x in open_problems(p)))
fake_p = dict(frames=[dict(v=[dict(problems=[])], pick=0)], ends={'0': dict(v=[dict(problems=['手画错'])], pick=0)})
check('模型不收结束画面：结束画面的问题不拦', open_problems(fake_p) and open_problems(fake_p, ends=False) == [])
k = A(me, op='make', id=jid, tool='kling', expect=A(me, op='quote', id=jid, tool='kling')['usd'], accept_problems=True)
check('用户确认后才继续', k['status'] == 'queued')
db.q("UPDATE MyVideoJob SET status='deleted' WHERE id=?", [jid])

# ---------- 7 不收尾帧的模型：不画结束画面、不收钱，结尾姿势写进下一镜开头 ----------
check('判断要不要画结束画面', wants_ends({'tools': []}) and wants_ends({'tools': ['kling']}) and not wants_ends({'tools': ['muse']}) and not wants_ends({'tools': ['muse', 'museapp']}) and wants_ends({'tools': ['muse', 'kling']}))
j = A(me, op='new', story='阿花和别的狗吵架互叫', duration=15, tools=['muse']); drain(w); j = read_job(me, j['id'])
check('写分镜时就知道模型不收尾帧：要求把结尾写进下一镜开头', '不收结束画面' in ai.writes[-1] and j['params']['tools'] == ['muse'])
sb = j['params']['storyboard']; sb['shots'][1]['end'] = '阿花坐在小明脚边'; n = ai.img_calls
check('价格不算结束画面', raises(lambda: A(me, op='draw', id=j['id'], storyboard=sb, tools=['muse'], expect=draw_usd(4, 1)), ValueError, '价格'))
A(me, op='draw', id=j['id'], storyboard=sb, tools=['muse'], expect=draw_usd(3, 1)); drain(w); p = read_job(me, j['id'])['params']
check('Muse：不画结束画面', p['ends'] == {} and ai.img_calls == n + 4 and p['tools'] == ['muse'], f'{ai.img_calls - n}')
nxt = text_of(next(x for x in ai.refs[n:] if 'OPENING FRAME of shot 3;' in text_of(x)))
check('上一镜的结尾姿势写进下一镜开头的要求', '阿花坐在小明脚边' in nxt and 'CONTINUITY' in nxt)
j = A(me, op='new', story='y', duration=15); drain(w); sb = read_job(me, j['id'])['params']['storyboard']
A(me, op='draw', id=j['id'], storyboard=sb, tools=['kling'], expect=draw_usd(4, 1)); drain(w)
check('可灵：照样画结束画面', read_job(me, j['id'])['params']['ends'].get('1', {}).get('v'))

# ---------- 页面 ----------
html = (Path(ROOT) / 'anime.html').read_text()
check('页面：分镜里显示配角、说话时刻、漏掉的情节、建议加秒数、先选模型', all(x in html for x in ('data-ex=', 'data-la=', 'plot_missing', 'need_sec', 'id="bt"')))
check('页面：生成前列出问题、确认后带 accept_problems', 'accept_problems' in html and 'q.problems' in html)
check('页面不用 sunshine 色', '#FFC24B' not in html.upper())
print('全部通过' if ok and T.ok else '有失败'); sys.exit(0 if ok and T.ok else 1)

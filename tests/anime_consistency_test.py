"""2026-12-20《彩钻借你戴一天》查出来的两类问题：结束画面把已经离开的人画回来；道具、鞋子前后对不上。假接口，不连外部服务。
运行：python3 tests/anime_consistency_test.py"""
import copy, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import anime_test as T                            # noqa: E402  复用假接口
import animator                                   # noqa: E402
from _anime import clean, draw_usd, items_in, n_ends, patch, to_draw   # noqa: E402
from job import read_job                          # noqa: E402
from fakes import Resp                            # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


BOARD = {'title': '借彩钻', 'style': '暖光', 'music_zh': '轻快', 'music': 'x', 'props': '彩钻一颗', 'cast': [{'name': '小明', 'outfit': ''}, {'name': '阿花', 'outfit': ''}],
         'locs': [{'id': 'L1', 'name': '客厅', 'desc': '有沙发和大窗户的客厅，光从左边来'}],
         'items': [{'name': '彩钻', 'desc': '李子大小，七彩渐变'}, {'name': '小盒', 'desc': '天蓝色圆盒'}, {'name': '', 'desc': '没名字'}, {'name': '彩钻', 'desc': '重复'}, {'name': '杯子', 'desc': '黄色'}, {'name': '第四样', 'desc': '超出'}],
         'shots': [{'sec': 4, 'loc': 'L1', 'who': ['小明'], 'frame': '小明看着平板', 'action': '一颗彩钻飞出来', 'cam': '中景', 'line': ''},
                   {'sec': 5, 'loc': 'L1', 'who': ['小明', '阿花'], 'frame': '小明站在门口，阿花趴在桌边', 'action': '小明走进厨房，阿花叼走彩钻', 'cam': '远景', 'line': '', 'items': ['小盒', '不存在'],
                    'end': '桌上的盒子空了，阿花叼着彩钻', 'end_who': ['阿花', '路人']},
                   {'sec': 4, 'loc': 'L1', 'who': ['小明', '阿花'], 'frame': '小明拿着彩钻', 'action': '小明笑了', 'cam': '近景', 'line': '', 'end_who': ['小明']}]}


class AI(T.AI):
    def __init__(self):
        super().__init__(); self.checks = []; self.compares = []; self.found = []; self.directs = []; self.vets = []; self.conflict = ''; self.bad = []; self.prompts = []
    def post(self, url, headers=None, json=None, timeout=None):
        J = __import__('json'); parts = [c for m in (json or {}).get('messages', []) if isinstance(m['content'], list) for c in m['content']]; text = '\n'.join(c.get('text', '') for c in parts)
        out = None
        if '编剧兼分镜师' in text:
            self.ask = text; out = BOARD
        elif '只找【前后不一致】' in text:
            self.compares.append((text, sum(c['type'] != 'text' for c in parts))); out = self.found if isinstance(self.found, str) else {'issues': self.found}
        elif '核对一张动画分镜图' in text:
            self.checks.append(text); out = {'problems': self.bad.pop(0) if self.bad else []}
        elif '必须正好停在【尾图】上' in text:
            self.vets.append(text); out = 'x' if self.conflict is None else {'conflict': self.conflict}
        elif 'one image-to-video prompt per shot' in text:
            self.directs.append(text)
            if self.prompts:
                out = {'prompts': {str(i): self.prompts[0] for i in range(3)}}; self.prompts.pop(0)
        if out is None:
            return super().post(url, headers, json, timeout)
        return Resp(200, {'content': [{'type': 'text', 'text': out if isinstance(out, str) else J.dumps(out, ensure_ascii=False)}], 'stop_reason': 'end_turn', 'usage': {'input_tokens': 1, 'output_tokens': 1}})


db, me, blob, vid, _, w, L = T.setup(); ai = AI(); w.anime.post = ai.post; w.planner.post = ai.post; animator.PARALLEL = 1
A, drain = T.A, T.drain
text_of = lambda parts: '\n'.join(x.get('text', '') for x in parts)

j = A(me, op='new', story='借彩钻', duration=13); jid = j['id']; drain(w); sb = read_job(me, jid)['params']['storyboard']
check('道具：去掉没名字、重复的，最多 3 样，各有编号', [(x['id'], x['name']) for x in sb['items']] == [('P1', '彩钻'), ('P2', '小盒'), ('P3', '杯子')], str(sb['items']))
check('结束时谁还在：只留这一镜的人；没有结束画面的不记', sb['shots'][1]['end_who'] == ['阿花'] and 'end_who' not in sb['shots'][2] and 'end_who' not in sb['shots'][0])
check('再核对一遍不变（编号稳定）', clean(sb, read_job(me, jid)['params']['roster']) == sb)
less = clean(dict(sb, items=sb['items'][1:]), read_job(me, jid)['params']['roster'])
check('删掉一样道具，别的编号不变', [x['id'] for x in less['items']] == ['P2', 'P3'])
check('老分镜没有这些字段也能用', clean({k: v for k, v in sb.items() if k != 'items'}, read_job(me, jid)['params']['roster'])['items'] == [])
check('开始画面只算看得见的道具，结束画面算到最后', [x['name'] for x in items_in(sb, sb['shots'][0])] == [] and [x['name'] for x in items_in(sb, sb['shots'][1])] == ['小盒'] and [x['name'] for x in items_in(sb, sb['shots'][1], True)] == ['彩钻', '小盒'])
check('改了动作、结束文字、人：旧的「谁还在」作废；只改台词不动', all('end_who' not in patch(sb['shots'][1], u) for u in ({'action': '小明坐下'}, {'end': '都在'}, {'who': ['小明']})) and patch(sb['shots'][1], {'line': '小明：嗨'})['end_who'] == ['阿花'])
check('编剧规则：离开的人、进门、道具都写进要求', all(x in ai.ask for x in ('end_who', '身体正对门洞', '先给每样画一张定稿图')))

cost = draw_usd(len(sb['shots']) + n_ends(sb), to_draw(sb))
check('报价算上道具定稿图', cost == draw_usd(4, 4), str(cost))
ai.found = [{'shot': 3, 'end': False, 'problem': '彩钻变成粉色，应照定稿'}, {'shot': 2, 'end': True, 'problem': '盒子颜色不对'}, {'shot': 99, 'problem': '不存在的镜头'}, 'x']
A(me, op='draw', id=jid, storyboard=sb, expect=cost); drain(w); j = read_job(me, jid); p = j['params']
check('画完：场景、3 样道具、3 镜、1 张结束画面', j['status'] == 'drawn' and not j['error'] and ai.img_calls == 8 and set(p['plates']) == {'L1', 'P1', 'P2', 'P3'}, f'{ai.img_calls} {j["error"]}')
refs = [text_of(x) for x in ai.refs]
check('道具先画，只画这一样东西', all('PROP DESIGN REFERENCE' in x for x in refs[1:4]) and 'FRAME (Chinese)' in refs[4])
check('还没出现的道具不给参考图（免得提前画出来），看得见的才给', 'PROP 彩钻' not in refs[4] and 'PROP 小盒, approved' in refs[5] and 'PROP 彩钻, approved' in refs[6])
end = refs[7]
check('结束画面：只要还在的人，离开的明确去掉', 'CLOSING FRAME' in end and 'exactly 1 in the frame' in end and '小明 left the room' in end and 'CHARACTER 小明' not in end and '桌上的盒子空了' in end, end[:300])
chk = ai.checks[-1]
check('检查结束画面：离开的人不在才对', '应该出场的角色：阿花' in chk and '小明在这一镜里已经离开，不该再出现' in chk and '【小明 定稿】' not in chk)
check('前后对比：所有图和道具定稿一起看', len(ai.compares) == 1 and ai.compares[0][1] == 7 and '【道具定稿 彩钻】' in ai.compares[0][0])
pr = lambda f: f['v'][f['pick']]['problems']
check('对不上的记在那一张上，编错镜号的不理', pr(p['frames'][2]) == [animator.CROSS + '彩钻变成粉色，应照定稿'] and pr(p['ends']['1']) == [animator.CROSS + '盒子颜色不对'] and pr(p['frames'][0]) == [])

ai.found = []
A(me, op='redraw', id=jid, items=[dict(loc='P1', note='再大一点')], expect=draw_usd(1)); drain(w); p = read_job(me, jid)['params']
check('道具可以单独重画；重新对比后旧提示清掉', len(p['plates']['P1']['v']) == 2 and 'Object (Chinese): 彩钻' in text_of(ai.refs[-1]) and '再大一点' in text_of(ai.refs[-1]) and pr(p['frames'][2]) == [] and ai.img_calls == 9)
ai.found = '坏掉的回答'
A(me, op='redraw', id=jid, items=[dict(i=0, note='x')]); drain(w); j = read_job(me, jid)
check('前后对比没做成，不影响画图', j['status'] == 'drawn' and not j['error'] and len(j['params']['frames'][0]['v']) == 2)

# 旧分镜：没写结束时谁还在
A(me, op='redraw', id=jid, items=[dict(end=1, text='阿花叼着彩钻回头看')]); drain(w); p = read_job(me, jid)['params']
check('用户改了结束文字：按动作判断谁还在，不再死扣名单', 'end_who' not in p['storyboard']['shots'][1] and '已经走出画面、出门的人不在是对的' in ai.checks[-1] and 'walked out of view' in text_of(ai.refs[-1]))

A(me, op='pick', id=jid, end=1, k=0)
q = A(me, op='quote', id=jid, tool='muse'); p = read_job(me, jid)['params']; p['storyboard']['shots'][1]['end_who'] = ['阿花']
db.q('UPDATE MyVideoJob SET params=? WHERE id=?', [json.dumps(p, ensure_ascii=False), jid])
A(me, op='make', id=jid, tool='muse', expect=q['usd']); drain(w); j = read_job(me, jid); d = ai.directs[-1]
check('写动作提示词时：带道具定稿、说明谁已经离开', 'KEY PROP 彩钻' in d and 'have left the view and stay away: 小明. Still visible: 阿花' in d and j['status'] == 'done', str(j.get('error')))

import segredo, inspect                           # noqa: E402
n = []; w.planner.review = lambda *a, **k: n.append(a) or dict(verdict='good', summary='', issues=[])
T._redo.request(me, jid, dict(id=jid, n=0, op='redo', seg=0, mode='muse', note='慢一点'), 30, read_job); drain(w)
check('动画重做后的复核：带上全部分镜图和真正的剪辑点', n and len(n[-1][4]) == 4 and n[-1][5] == read_job(me, jid)['tasks'][0]['cut_times'], str([len(x[4]) for x in n]))
# ---------- 2026-12-20：人物定在原地（首尾图同一个姿势 + 提示词写「保持走路的姿势」） ----------
ai.bad = [['小明还站在原地']]; n = ai.img_calls
k = A(me, op='reopen', id=jid)['id']; A(me, op='redraw', id=k, items=[dict(end=1)]); drain(w); p = read_job(me, k)['params']; e = p['ends']['1']
check('结束画面有硬伤：自动重画一次，带着问题，用好的那张', ai.img_calls == n + 2 and '小明还站在原地' in text_of(ai.refs[-1]) and not pr(e) and e['pick'] == len(e['v']) - 1)
check('检查结束画面时带上开始画面，比对该动的人动没动', '【同一镜的开始画面】' in ai.checks[-1] and '定在原地' in ai.checks[-1])
check('每个模型的老毛病、起步要快，都写进要求', all(x in ai.directs[-1] for x in ('START FAST', animator.HABITS['muse'])))

OKP = 'SCENE\nA room.\nFIRST FRAME\nShe is in a walking pose.\nACTION\n' + 'The girl walks from the sofa to the door and leaves. ' * 5; ICE = OKP + 'She maintains her rightward walking pose.'
ai.prompts = [ICE, OKP]; ai.conflict = '小明在首尾两张图里站在同一处'; v = len(ai.vets); d = len(ai.directs); sent = len(vid.full)
q = A(me, op='quote', id=k, tool='kling'); A(me, op='make', id=k, tool='kling', expect=q['usd']); drain(w); j = read_job(me, k); t = j['tasks'][0]; s = t['segs'][1]
check('花钱前核首尾图：矛盾的结束画面不交给模型，并告诉用户', j['status'] == 'done' and len(ai.vets) == v + 1 and s['last'] is None and s['end_dropped'] and '第 2 镜的结束画面和剧本对不上' in t['warn'] and [len(x['images']) for x in vid.full[sent:]] == [1, 1, 1], str(j.get('error')) + str(t.get('warn')))
check('没用结束画面时，结束的样子改用文字交代', 'Shot 1 should end like this' in ai.directs[-1] and 'LAST FRAME of shot 1' not in ai.directs[-1])
check('提示词把人写成定格：打回重写；首帧描述里可以写', len(ai.directs) == d + 2 and 'freezes a person in mid-step' in ai.directs[-1] and s['prompt_en'] == OKP.strip())
for c, name, imgs in (('', '首尾图没矛盾：照常交给模型', 2), (None, '核对没做成：照旧用，不耽误', 2)):
    ai.conflict = c; k2 = A(me, op='reopen', id=k)['id']; sent = len(vid.full); q = A(me, op='quote', id=k2, tool='kling'); A(me, op='make', id=k2, tool='kling', expect=q['usd']); drain(w)
    s = read_job(me, k2)['tasks'][0]['segs'][1]; check(name, sorted(len(x['images']) for x in vid.full[sent:]) == [1, 1, imgs] and bool(s.get('end_ok')) == (c == ''), str(s.get('end_dropped')))
ai.conflict = '小明没离开'; sent = len(vid.full); v = len(ai.vets)
T._redo.request(me, k2, dict(id=k2, n=0, op='redo', seg=0, mode='kling', note='快一点'), 30, read_job); drain(w)
check('重做别的段不核这一段', len(ai.vets) == v)
T._redo.request(me, k2, dict(id=k2, n=0, op='redo', seg=1, mode='kling', note='快一点'), 30, read_job); drain(w); t = read_job(me, k2)['tasks'][0]
check('旧片重做这一段时也会核：矛盾的不再锁结尾', len(ai.vets) == v + 1 and t['segs'][1]['last'] is None and len(vid.full[-1]['images']) == 1, str(t['segs'][1]['takes'][-1].get('error')))
print('全部通过' if ok and T.ok else '有失败'); sys.exit(0 if ok and T.ok else 1)

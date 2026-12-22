"""动画故事：认角色 → 写分镜 → 画图（自动复查重画）→ 生成 → 拼接加字幕 → 失败代替、回到画面、重做一镜。
全部用假接口 + ffmpeg 真视频，不连外部服务。运行：python3 tests/anime_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _library as lib                        # noqa: E402
from _mvqueue import LocalDB                  # noqa: E402
from _owner import Owned                      # noqa: E402
from _anime import handle_post, cast_view, roster, clean, draw_usd   # noqa: E402
from _job import read_job                      # noqa: E402
import worker, _redo                          # noqa: E402
from planner import Planner                   # noqa: E402
from pipeline import probe, ffmpeg_bin        # noqa: E402
from finishing import subtitles               # noqa: E402
from media_fixture import sample_mp4          # noqa: E402
from fakes import FakeCompassAI, FakeVideo, Resp   # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def raises(fn, exc, word=''):
    try:
        fn(); return False
    except exc as e:
        return word in str(e)


def pic(color, size='640x360'):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s={size}', '-frames:v', '1', str(f)], check=True)
        return f.read_bytes()


PIC = {c: pic(c) for c in ('red', 'green', 'blue', 'gray')}
BOARD = {'title': '找饼干', 'style': '暖光', 'music_zh': '轻快', 'music': 'playful strings', 'props': '六块饼干',
         'cast': [{'name': '小明', 'outfit': '校服'}, {'name': '阿花', 'outfit': '不存在的衣服'}], 'locs': [{'id': 'L1', 'name': '客厅', 'desc': '有沙发和大窗户的客厅，光从左边来'}],
         'shots': [{'sec': 5, 'loc': 'L1', 'who': ['小明', '路人甲'], 'frame': '小明站着', 'action': '小明抬头', 'cam': '中景', 'line': '小明：饼干呢？'},
                   {'sec': 4, 'loc': 'L9', 'who': ['阿花', '阿花'], 'frame': '阿花坐着', 'action': '阿花摇尾巴', 'cam': '近景', 'line': ''},
                   {'sec': 99, 'loc': 'L1', 'who': ['小明', '阿花'], 'frame': '两个都在', 'action': '抱在一起', 'cam': '全景', 'line': '小明：抓到你了'}]}


class AI(FakeCompassAI):
    def __init__(self):
        super().__init__(); self.problems = []; self.img_calls = 0; self.refs = []; self.img_code = 200; self.direct_bad = False; self.prices = []
    def post(self, url, headers=None, json=None, timeout=None):
        if 'nano-banana' in url:
            self.img_calls += 1; self.refs.append(json['contents'][0]['parts'])
            if self.img_code != 200:
                return Resp(self.img_code, {'message': 'x'})
            return Resp(200, {'candidates': [{'content': {'parts': [{'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(PIC['gray']).decode()}}]}}], 'usageMetadata': {'priceCostUsd': 0.07}})
        text = '\n'.join(c.get('text', '') for m in (json or {}).get('messages', []) if isinstance(m['content'], list) for c in m['content'] if c['type'] == 'text')
        out = None
        if '编剧兼分镜师' in text:
            self.ask = text; out = BOARD
        elif '核对一张动画分镜图' in text:
            out = {'problems': self.problems.pop(0) if self.problems else []}
        elif 'one image-to-video prompt per shot' in text:
            out = {'prompts': {str(i): '短' if self.direct_bad else 'SCENE\nA warm living room.\n' + 'The boy looks up and smiles at the window. ' * 6 for i in range(3)}}
        if out is None:
            return super().post(url, headers, json, timeout)
        return Resp(200, {'content': [{'type': 'text', 'text': __import__('json').dumps(out, ensure_ascii=False)}], 'stop_reason': 'end_turn', 'usage': {'input_tokens': 10, 'output_tokens': 10}})


class Video(FakeVideo):
    def __init__(self): super().__init__(); self.full = []; self.bad = set(); self.all_bad = False
    def submit(self, base, token, task, prompt, ratio, images):
        self.full.append(dict(task=dict(task), images=images, prompt=prompt))
        if self.all_bad or task.get('seg') in self.bad:
            return None, '模拟拒绝', task['ratio']
        return super().submit(base, token, task, prompt, ratio, images)


class Blob:
    def __init__(self): self.files = {}
    def put(self, pathname, data, ct, ttl_days=None):
        u = f'https://blob.test/{pathname}?n={len(self.files)}'; self.files[u] = data; return u
    def delete(self, urls): [self.files.pop(u, None) for u in urls]


class Library:
    """素材原文件：红=小明平常，绿=小明校服，蓝=其他。"""
    def __init__(self, names): self.names = names; self.asked = []
    def photo(self, aid, frame='first'):
        n = self.names[aid]; self.asked.append(n); return PIC['green' if '校服' in n else 'red' if '正面' in n else 'blue']


def setup(style='C'):
    db, blob, vid, ai = LocalDB(':memory:'), Blob(), Video(), AI()
    me = Owned(db, 'u1'); names = {}
    root = lib.add_folder(me, '卡通人物')['id']; sub = lib.add_folder(me, '夏装', root)['id']; other = lib.add_folder(me, '别的')['id']
    for n, f in (('小明_C_正面', root), ('小明_C_侧面', root), ('小明_C_校服', sub), ('小明_C_1转面图', root), ('小明_C_3脸部特写', root), ('阿花 C 手绘 正面', root),
                 ('小明 阿花合照_C', root), ('小明_A_正面', root), ('路人_C_正面', other), ('夏装总览_C', sub)):
        names[lib._insert(me, 'image', n, f, 'ready', ext='jpg')['id']] = n
    lib.add_text(me, 'prompt', '角色说明', '小明：戴圆眼镜。\n阿花：狗。\n身高：阿花到小明腰。', root)
    L = Library(names)
    lens = {'n': 0}
    def get(u):
        if u in blob.files: return blob.files[u]
        lens['n'] += 1; return sample_mp4(5, False, '640x360')
    w = worker.Worker(db, blob, 'https://compass.test', 'tok', tempfile.mkdtemp(), http_get=get, submit=vid.submit, check=vid.check, poll_s=0, check_s=0, log=lambda *a: None, retry_s=0,
                      planner=Planner('https://compass.test', 'tok', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None), library=L)
    w.anime.post = ai.post; w._lib = lambda: L
    return db, me, blob, vid, ai, w, L


def drain(w):
    w.tick()
    for _ in range(2400):
        if not w.active: return
        time.sleep(.05)


A = lambda me, **k: handle_post(k, me, me, 30)

# 1 认角色
db, me, blob, vid, ai, w, L = setup()
r = roster(me, 'C')
check('只认「卡通人物」里的角色，两种命名都行', set(r['chars']) == {'小明', '阿花'}, str(list(r['chars'])))
check('衣服不包括设定图和总览', list(r['chars']['小明']['outfits']) == ['校服'] and not r['chars']['阿花']['outfits'])
check('合照、脸部特写、角色说明都找到', r['lineup'] and r['chars']['小明'].get('face') and '圆眼镜' in r['notes'])
check('页面角色表', [c['name'] for c in cast_view(me, 'C')['chars']] == list(r['chars']))
check('别的用户看不到我的角色', raises(lambda: roster(Owned(db, 'u2'), 'C'), ValueError, '「角色」里还没有'))
check('空故事不收', raises(lambda: A(me, op='new', story=' '), ValueError))

# 2 写分镜
j = A(me, op='new', story='阿花偷吃饼干', who=['小明', '阿花', '陌生人'], duration=15); jid = j['id']
check('排队写分镜；不认识的人去掉', j['status'] == 'plan_queued' and j['params']['who'] == ['小明', '阿花'])
check('还在排队时不能画', raises(lambda: A(me, op='draw', id=jid), PermissionError))
drain(w); j = read_job(me, jid); sb = j['params']['storyboard']
check('分镜写好', j['status'] == 'planned' and len(sb['shots']) == 3, str(j.get('error')))
check('不存在的人、场景、衣服、秒数都改正；总秒数凑到选的时长', sb['shots'][0]['who'] == ['小明'] and sb['shots'][1]['loc'] == 'L1' and sb['shots'][1]['who'] == ['阿花'] and clean(BOARD, r)['shots'][2]['sec'] == 10 and sum(s['sec'] for s in sb['shots']) == 15
      and {c['name']: c['outfit'] for c in sb['cast']} == {'小明': '校服', '阿花': ''})
check('角色和衣服写进给 AI 的要求', '校服' in ai.ask and '圆眼镜' in ai.ask)
check('超过 15 镜被拒', raises(lambda: clean(dict(sb, shots=sb['shots'] * 6), r), ValueError, '15'))
check('别人动不了我的动画', raises(lambda: A(Owned(db, 'u2'), op='draw', id=jid), LookupError))

# 3 画图：第一张查出问题 → 自动重画一次
check('价格对不上不提交', raises(lambda: A(me, op='draw', id=jid, expect=.01), ValueError, '价格'))
sb['shots'][2]['sec'] = 4
import animator; animator.PARALLEL = 1   # 顺序固定，好核对
ai.problems = [['没戴眼镜']]
j = A(me, op='draw', id=jid, storyboard=sb, expect=draw_usd(3, 1))
check('重复点只收一次', raises(lambda: A(me, op='draw', id=jid), PermissionError))
drain(w); j = read_job(me, jid); p = j['params']
check('画完等用户看', j['status'] == 'drawn' and not j['error'] and all(f['status'] == 'done' for f in p['frames']), str(j['error']))
check('有硬伤的自动重画一次，用没问题的那版', len(p['frames'][0]['v']) == 2 and p['frames'][0]['pick'] == 1 and [len(f['v']) for f in p['frames'][1:]] == [1, 1])
check('总共 1 场景 + 3 镜 + 1 重画', ai.img_calls == 5)
txt = ai.refs[2][0]['text']
check('重画时带着问题', '没戴眼镜' in txt)
check('参考图用这次的衣服、脸部特写和合照', {'小明_C_校服', '小明_C_3脸部特写', '小明 阿花合照_C'} <= set(L.asked) and '小明_C_正面' not in L.asked)
check('画图花费记账', abs(sum(u['usd'] for u in p['ai_usage'] if u['step'] == '画分镜图') - .35) < .001)

# 4 用户改图
j = A(me, op='edit', id=jid, i=1, shot=dict(line='阿花：汪'))
check('只改字幕不重画', j['status'] == 'drawn' and j['params']['storyboard']['shots'][1]['line'] == '阿花：汪' and ai.img_calls == 5)
A(me, op='redraw', id=jid, items=[dict(i=1, note='耳朵要竖起来', shot=dict(who=['阿花', '小明']))]); drain(w); p = read_job(me, jid)['params']
check('只重画这一张，意见和人物带进去', ai.img_calls == 6 and '耳朵要竖起来' in ai.refs[-1][0]['text'] and len(p['frames'][1]['v']) == 2 and p['frames'][1]['pick'] == 1 and p['storyboard']['shots'][1]['who'] == ['阿花', '小明'])
texts = lambda n: ' '.join(x.get('text', '') for x in ai.refs[n])
check('换了人：重新画，不拿上一版改', 'PREVIOUS VERSION, edit' not in texts(-1) and 'SET (empty' in texts(-1))
A(me, op='redraw', id=jid, items=[dict(i=1, note='尾巴尖要白', shot=dict(who=['阿花', '小明']))]); drain(w)
check('只写意见：在上一版上改，不再给场景图', 'PREVIOUS VERSION, edit' in texts(-1) and 'SET (empty' not in texts(-1) and '尾巴尖要白' in texts(-1))
check('换回旧版本', A(me, op='pick', id=jid, i=1, k=0)['params']['frames'][1]['pick'] == 0)
check('不存在的版本、镜头被拒', raises(lambda: A(me, op='pick', id=jid, i=1, k=7), LookupError) and raises(lambda: A(me, op='redraw', id=jid, items=[dict(i=9)]), LookupError))
ai.img_code = 403
A(me, op='redraw', id=jid, items=[dict(i=0, note='x')]); drain(w); j = read_job(me, jid)
check('没连公司网络：原来的图还在，写明原因', j['status'] == 'drawn' and len(j['params']['frames'][0]['v']) == 2 and j['params']['frames'][0]['error'], str(j['params']['frames'][0]['error'])[:50])
ai.img_code = 200

import planner as _pl; keep = w.anime._check; w.anime._check = lambda *a: None
A(me, op='redraw', id=jid, items=[dict(i=2)]); drain(w); v = read_job(me, jid)['params']['frames'][2]['v'][-1]
check('AI 没检查成：如实标出来，记成一处问题，不当成没问题', v.get('unchecked') and v['problems'] == [animator.NOCHECK]); w.anime._check = keep
check('账号到用量上限：说清楚哪天恢复', '2027-01-01' in _pl.friendly_claude(400, 'You have reached your specified API usage limits. You will regain access on 2027-01-01 at 00:00 UTC.'))

# 5 提示词没写成 → 失败 → 回到画面
q = A(me, op='quote', id=jid, tool='muse', resolution='720p')
check('报价：秒数和价格', q['duration'] >= 12 and q['usd'] > q['video_usd'] > 0, str(q))
ai.direct_bad = True; n = len(vid.full)
A(me, op='make', id=jid, tool='muse', resolution='720p', expect=q['usd'], accept_problems=True); drain(w); j = read_job(me, jid)   # 第 3 镜检查没做成：算一处问题，确认后才继续
check('提示词不合格就不提交视频', j['status'] == 'failed' and len(vid.full) == n and '没有扣视频费' in j['tasks'][0]['error'])
j = A(me, op='reopen', id=jid); check('失败后原地回到画面，图都在', j['id'] == jid and j['status'] == 'drawn' and not j['tasks'] and len(j['params']['frames'][0]['v']) == 2)
ai.direct_bad = False

# 6 生成：第 2 镜失败用静止画面代替，字幕照加
vid.bad = {1}
A(me, op='make', id=jid, tool='muse', resolution='720p', sound='music', expect=q['usd'], accept_problems=True); drain(w); j = read_job(me, jid); t = j['tasks'][0]
check('一镜失败，片子照样出来', j['status'] == 'done' and t['status'] == 'done' and t['segs'][1].get('still') and '第 2 镜' in t.get('warn', ''), str(t.get('error')))
info = probe(t['local']); want = sum(probe(s['local'])['dur'] for s in t['segs'])
check('成片 1920 宽，两刀硬切，只剪掉接缝处停住的几帧', info['w'] == 1920 and info['h'] == 1080 and len(t['cut_times']) == 2 and 0 <= want - info['dur'] < 1, f'{info["dur"]:.2f} / {want:.2f}')
check('字幕加上了，不调色不裁切', t['cine'].get('plain') and t['cine']['subs'])
first = [x['images'] for x in vid.full[n:]]
check('每镜只给自己的首帧', all(len(x) == 1 for x in first), str([len(x) for x in first]))
check('配乐加上了', t.get('music') == 'ok', str(t.get('music')))
check('每镜时长和报价一致', [s['duration'] for s in t['segs']] == q['secs'])
Path('/tmp/mv_anime_sub.jpg').unlink(missing_ok=True)
subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-ss', '1.5', '-i', t['local'], '-frames:v', '1', '/tmp/mv_anime_sub.jpg'])

# 7 重做失败那一镜：不锁到下一镜
vid.bad = set(); n = len(vid.full)
RD = lambda **k: _redo.request(me, jid, dict(id=jid, n=0, **k), 30, read_job)
RD(op='redo', seg=1, mode='kling', note='尾巴要摇起来'); drain(w); j = read_job(me, jid); t = j['tasks'][0]
sub = vid.full[n:]
check('重做只提交这一镜，首帧还是分镜图，不锁到下一镜', len(sub) == 1 and len(sub[0]['images']) == 1, str([len(x['images']) for x in sub]) + str(j.get('error')))
check('重做后片子还是动画后期（字幕在）', j['status'] == 'done' and t['cine'].get('plain') and t['cine']['subs'], str(t.get('cine')))

# 8 做好的可以拿同样的画面再做一版
k = A(me, op='reopen', id=jid)
check('复制一份回到画面，原片不动', k['id'] != jid and k['status'] == 'drawn' and not k['tasks'] and read_job(me, jid)['status'] == 'done' and 'ai_usage' not in k['params'])
check('复制的这份也能报价', A(me, op='quote', id=k['id'], tool='kling', resolution='1080p')['usd'] > 0)
vid.all_bad = True
A(me, op='make', id=k['id'], tool='kling', resolution='1080p', accept_problems=True); drain(w); f = read_job(me, k['id'])
check('所有镜头都失败才算失败', f['status'] == 'failed', f['status'])

# 9 重启接着画
j2 = A(me, op='reopen', id=k['id']); p = j2['params']; p['frames'][2]['status'] = 'drawing'
db.q('UPDATE MyVideoJob SET status=?, params=? WHERE id=?', ['drawing', json.dumps(p), k['id']]); n = ai.img_calls
w.resume()
for _ in range(600):
    if not w.active: break
    time.sleep(.05)
check('重启后只接着画没画完的那张', ai.img_calls == n + 1 and read_job(me, k['id'])['status'] == 'drawn')

# 10 清理
d = w.anime.dir(jid); os.utime(d, (1, 1)); d2 = w.anime.dir(k['id']); os.utime(d2, (1, 1)); d3 = w.anime.dir('别的队列'); os.utime(d3, (1, 1))
w.cleanup_cache()
check('只清自己队列里已做完的旧动画', not d.exists() and d2.exists() and d3.exists())
check('字幕里的特殊符号不会破坏格式', '{' not in subtitles(['a{b}\\N'], [0, 4], 1920, 1080).split('[Events]')[1] and subtitles(['', None], [0, 4, 8], 1920, 1080) == '')
if __name__ == "__main__":
    print("全部通过" if ok else "有失败"); sys.exit(0 if ok else 1)

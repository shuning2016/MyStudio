"""按模型分开的提示词写法（2026-12-22）：Muse / Veo 一段自然英文、可灵短块、Seedance 保留块结构；不要秒级时间表；
只收首帧的模型（TOOLS[tool]['last'] 为 False）不提尾帧；检查器不再逼写 mm / km/h / Kelvin / HANDOFF；改写不越改越长。
全部用假模型，不花钱。运行：python3 tests/prompt_style_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import json, os, re, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import skillbook, animator, _core               # noqa: E402
from planner import Planner                      # noqa: E402
from pipeline import ffmpeg_bin                  # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)

TOOLS = list(_core.TOOLS)
OPEN = [t for t in TOOLS if not _core.locks_end(t)]          # 只收首帧（目前是 muse / museapp）
LOCKED = [t for t in TOOLS if _core.locks_end(t)]
END_WORDS = re.compile(r'last[- ]frame|END STATE|HANDOFF', re.I)
CHART = re.compile(r'timing chart|chart in seconds|\b0\.0\s*s\b', re.I)
check('有只收首帧的模型可测', OPEN and set(OPEN) >= {'muse', 'museapp'}, OPEN)

# ---------- 1 按模型的模板和预算 ----------
for t in ('muse', 'museapp', 'veo'):
    check(f'{t}：一段自然英文，预算 600–1000 字', skillbook.fmt(t) == 'paragraph' and 600 <= skillbook.BUDGET[t] <= 1000, (skillbook.fmt(t), skillbook.BUDGET[t]))
check('可灵：≤1200 字，少量块标题', skillbook.fmt('kling') == 'compact' and skillbook.BUDGET['kling'] <= 1200)
check('Seedance：保留块结构', skillbook.fmt('seedance') == 'blocks')
for t in TOOLS:
    for chained in (False, True):
        hr = skillbook.house_rules(t, 'music', 0, chained)
        tag = f'{t}{"（多段）" if chained else ""}'
        check(f'{tag} 规则：写明这个模型的预算', f'within {skillbook.BUDGET[t]} characters' in hr, hr[:300])
        check(f'{tag} 规则：没有 km/h、Kelvin、FOV 锚点、秒级时间表', not re.search(r'km/h|Kelvin|anchor table|timing chart', hr), re.findall(r'km/h|Kelvin|anchor table|timing chart', hr))
        check(f'{tag} 规则：动作按顺序写（then / as），不写秒数', 'then' in hr and 'timestamps' in hr)
        check(f'{tag} 规则：表演只写看得见的，MOTIVE/GOAL/OBSTACLE 不进提示词', 'MOTIVE' in hr and 'one change of expression' in hr)
        check(f'{tag} 规则：管线自己的话不带否定句式', not skillbook.NEG.search(hr) and 'No cut' not in hr, skillbook.NEG.findall(hr))
        if t in OPEN:
            check(f'{tag} 规则：不出现 last-frame / END STATE / HANDOFF', not END_WORDS.search(hr), END_WORDS.findall(hr))
            check(f'{tag} 规则：结尾只写一句主动作完成后的姿势', 'pose after the main action' in hr)
        else:
            check(f'{tag} 规则：有尾帧的照旧说明尾帧管什么', 'Last-frame image' in hr)
        if skillbook.fmt(t) == 'paragraph':
            check(f'{tag} 规则：一段话，不分块', 'ONE plain English paragraph' in hr and 'block structure' not in hr)
check('Seedance 规则：块结构、最多 2–3 拍、不用 30 秒时间线', all(x in skillbook.house_rules('seedance', 'music') for x in ('block structure', '2–3 beats', '30-SECOND TIMELINES')))
check('多段 Seedance / 可灵仍可用 HANDOFF 块（不强制）', 'HANDOFF OUT' in skillbook.house_rules('kling', 'music', 0, True) and 'HANDOFF OUT' in skillbook.house_rules('seedance', 'music', 0, True))
check('多段 Veo（一段话）：结尾一句仍在动，不用 HANDOFF 块', 'HANDOFF' not in skillbook.house_rules('veo', 'music', 0, True) and 'still moving' in skillbook.house_rules('veo', 'music', 0, True))

# WRITER 全文只给 Seedance
W = skillbook.load(skillbook.WRITER)
pick = lambda t: skillbook.pick('我们三个在鸭川散步', [{'people': True}], 1, tool=t)
for t in TOOLS:
    names = [n for n, _ in pick(t)]
    txt = skillbook.bundle(pick(t), 1, '', tool=t)
    check(f'{t}：写法 skill 都在（名字照旧）', skillbook.WRITER in names)
    if t == 'seedance':
        check('seedance：WRITER 全文', W in txt)
    else:
        w = skillbook.skill_text(skillbook.WRITER, 1, '', tool=t)
        check(f'{t}：WRITER 只取「只写看得见、正面说法」几条', 'WRITE THE VISIBLE' in w and 'Positive only' in w and len(w) < 3000 and w in txt, len(w))
        check(f'{t}：不带 30 秒时间线、HARD CUT、v2v、km/h', not re.search(r'30-SECOND|HARD CUT|V2V|km/h|FOV', w), re.findall(r'30-SECOND|HARD CUT|V2V|km/h|FOV', w))
check('不给工具时照旧（分镜页显示用）', skillbook.skill_text(skillbook.WRITER, 1) == W)
check('只收首帧的模型：转场 skill 只取「什么时候切」那段', 'HANDOFF' not in skillbook.skill_text(skillbook.TRANSITIONS, 2, '', tool='muse')
      and 'Cutting between photos' in skillbook.skill_text(skillbook.TRANSITIONS, 2, '', tool='muse'))

# ---------- 4 检查器 ----------
lint = skillbook.lint
PARA = ('The first-frame image sets the two sisters, their faces, clothes and the sunny living room. The older girl with round glasses kneels by the sofa on the left; '
        'the younger girl with pigtails stands by the window on the right. The older girl pulls a small pink-and-blue gem from under the sofa, then lifts it high '
        'as the younger girl runs over and leans in to look, eyes wide. Medium shot, the camera stays locked off at eye level; pans under 5° per second are fine. '
        'Warm afternoon light from the window, hand-drawn style with clean warm-brown lines. The shot ends with both girls close together, the gem held up between them.')
seg = dict(duration=5, first=0, last=None)
check('一段话、没写 mm / km/h / Kelvin、出现 5°：Muse 通过', lint(PARA, seg, 'museapp') == [], lint(PARA, seg, 'museapp'))
check('样例长度在 Muse 预算里', 600 <= len(PARA) <= skillbook.BUDGET['museapp'], len(PARA))
check('Muse 超过 1000 字：报太长', any('too long' in x for x in lint(PARA + ' The gem sparkles.' * 40, seg, 'muse')))
check('Muse 提示词里写 last-frame / END STATE / HANDOFF：报出来', all(any('first-frame image only' in x for x in lint(PARA + ' ' + w, seg, 'muse')) for w in ('The last-frame image shows them.', 'END STATE: they smile.', 'HANDOFF OUT: still moving.')))
check('Muse 写成分块：要求改成一段话', any('one paragraph' in x for x in lint('SCENE\n' + PARA + '\nCAMERA\nLocked off.', seg, 'muse')))
check('秒级时间表：报出来', any('beats in order' in x for x in lint(PARA + ' 0.0–0.6 s she settles · 0.6–1.0 s anticipation · 1.0–1.6 s main action.', seg, 'kling')))
for bad in ('The camera does not cut.', "She doesn't turn around.", 'He never stops smiling.'):
    check(f'否定句式「{bad}」：报出来', any('negative' in x for x in lint(PARA + ' ' + bad, seg, 'muse')))
check('普通的 no / without 不算否定句式（只拦 does not / never + 动词）', not any('negative' in x for x in lint(PARA + ' A clean frame without text, no extra people.', seg, 'muse')))
chain = dict(duration=5, first=0, last=1, has_prev=True, has_next=True)
LK = 'The first-frame image sets the family; the last-frame image is the closing frame the shot reaches. ' + PARA
check('多段可灵没写 HANDOFF 块：不再强制', not [x for x in lint(LK, chain, 'kling') if 'HANDOFF' in x], lint(LK, chain, 'kling'))
check('有尾帧的模型漏写尾帧：照旧提示', any('last-frame' in x for x in lint(PARA, dict(seg, last=1), 'kling')))
check('不再要求写 mm、不再查 FOV 锚点', not [x for x in lint(LK.replace('5°', '23°'), dict(seg, last=1), 'seedance') if 'mm' in x or 'FOV' in x])

# ---------- 6 改写不越改越长 ----------
check('改写上限 = max(预算, 旧长度 × 1.1)', skillbook.revise_limit('muse', 'x' * 2000) == 2200 and skillbook.revise_limit('muse', 'x' * 500) == skillbook.BUDGET['muse'])
check('REVISE_SLACK 收紧（≤ 300）', skillbook.REVISE_SLACK <= 300)
OLD = PARA
iss = [dict(who='user', at=None, desc='妹妹没跑过来')]
T = [dict(issue=1, cause='prompt', why='第 2 秒妹妹还在窗边')]
grow = dict(triage=T, edits=[dict(issue=1, find='as the younger girl runs over', replace='as the younger girl runs over ' + 'very quickly ' * 30, zh='加长')])
check('改写后超过上限：退回', any('limit' in x for x in skillbook.check_revision(OLD, grow, iss, seg, 'muse')[3]))
cut = dict(triage=T, edits=[dict(issue=1, find=' pans under 5° per second are fine.', replace='', zh='删掉没用的一句')])
new, _, _, bad = skillbook.check_revision(OLD, cut, iss, seg, 'muse')
check('允许删掉失效的句子', not bad and len(new) < len(OLD), bad)

# ---------- 2/3/5 动画提示词 ----------
with tempfile.TemporaryDirectory() as td:
    f = os.path.join(td, 'a.jpg'); subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=640x360', '-frames:v', '1', f], check=True)
    IMG = open(f, 'rb').read()
class FP:
    def __init__(s, reply): s.texts = []; s.reply = reply
    def chat(s, content, **k):
        s.texts.append('\n'.join(c['text'] for c in content if c.get('type') == 'text')); return json.dumps({'prompts': {'0': s.reply}})
    _prompts = staticmethod(Planner._prompts)
def job(end=''):
    return {'id': 'j1', 'prompt': '姐姐找到了彩钻，妹妹跑过来看', 'params': {'style_key': 'C', 'sound': 'music', 'plates': {},
            'storyboard': {'style': '暖色午后光', 'props': '一颗彩钻：拇指大小，粉蓝两色', 'items': [],
                           'shots': [{'who': ['姐姐', '妹妹'], 'frame': '中景：姐姐蹲在沙发边', 'action': '姐姐摸出彩钻举起来，妹妹跑过来看', 'cam': '中景；固定机位', 'line': '', 'end': end}]}}}
def direct(tool, last=None, reply=PARA, end='两人凑在一起看彩钻'):
    fp = FP(reply); a = animator.Anime(fp, None, 'b', 't', tempfile.mkdtemp(), lambda p: p, log=lambda *x: None)
    t = {'tool': tool, 'segs': [{'i': 0, 'duration': 5, 'first': 0, 'last': last}], 'cues': []}
    a.direct(job(end), t, [IMG, IMG]); return fp.texts, t
for tool in TOOLS:
    texts, t = direct(tool)
    ask = texts[0]; lim = skillbook.anime_budget(tool)
    check(f'动画·{tool}：没有秒级时间表要求', not CHART.search(ask), CHART.findall(ask))
    check(f'动画·{tool}：一个主动作 + 一个反应，第一帧就在动，结尾停在清楚的姿势', all(x in ask for x in ('ONE main action', 'one reaction', 'already moving in the first frame', 'clear, readable pose')))
    check(f'动画·{tool}：道具开头描述一次，之后用简称', 'once, at the start' in ask and 'SAME phrase' not in ask)
    check(f'动画·{tool}：其他人有自然的小动作', 'small natural movements' in ask and 'only one moves at a time' not in ask)
    check(f'动画·{tool}：字数上限按模型（留出代码加的人数那句）', f'at most {lim - 260} characters' in ask and lim <= skillbook.BUDGET[tool])
    check(f'动画·{tool}：提示词写进分镜，最后带人数那句', t['segs'][0]['prompt_en'].startswith(PARA) and 'nobody appears twice' in t['segs'][0]['prompt_en'])
    if tool in OPEN:
        check(f'动画·{tool}：不出现 last-frame / LAST FRAME / END STATE / HANDOFF', not END_WORDS.search(ask), END_WORDS.findall(ask))
        check(f'动画·{tool}：结尾写一句主动作完成后的姿势', 'pose after the main action' in ask)
    if skillbook.fmt(tool) == 'paragraph':
        check(f'动画·{tool}：一段话，不分块', 'ONE plain English paragraph' in ask and 'STYLE LOCK' not in ask)
check('动画·Muse 预算 ≤ 1000', skillbook.anime_budget('museapp') <= 1000)
# Muse 超过 30 秒：第二段接着上一段拍，不是切到新照片
asks = []; P = Planner('b', 't', claude_key='x')
P.chat = lambda c, **k: (asks.append(c[1]['text']), json.dumps({'prompts': {'a': PARA, 'b': PARA}}))[1]
P.compile('海边', dict(photos=[dict(i=1)]), 'muse', [dict(key='a', duration=30, first=0, last=None), dict(key='b', duration=15, first='prev', last=None)], [], 'music')
check('Muse 续拍：说明是接着拍，整份要求不提尾帧', 'continues this take' in asks[0] and 'closing picture of the previous segment' in asks[0] and not END_WORDS.search(asks[0]), END_WORDS.findall(asks[0]))
P.compile('海边', dict(photos=[dict(i=1), dict(i=2)]), 'muse', [dict(key='a', duration=5, first=0, last=None), dict(key='b', duration=5, first=1, last=None)], [], 'music')
check('Muse 换照片：说明是切过去', 'a cut to the next photo' in asks[-1] and 'continues this take' not in asks[-1])
texts, _ = direct('seedance', last=1)
check('有尾帧的模型：照旧给结束画面、落在上面', 'LAST FRAME of shot 0' in texts[0] and 'lands exactly on it' in texts[0])
texts, t = direct('museapp', reply='SCENE\nA room.\nACTION\n0.0–0.6 s she settles · 0.6–1.0 s she leans · 1.0–1.6 s she grabs. ' + 'x ' * 80)
check('动画·Muse 写成分块 + 秒级时间表：打回重写一次', len(texts) == 2 and 'one paragraph' in texts[1] and 'beats in order' in texts[1], texts[-1][-400:])

# ---------- skill 文件 ----------
A = skillbook.load(skillbook.ANIMATION)
check('动画 skill：删掉「四人以上只一人动」', 'only one moves at a time' not in A and 'small natural movements' in A)
check('动画 skill：没有秒级时间表示例', not re.search(r'\d\.\d\s*[–-]\s*\d\.\d', A) and 'Beat order' in A, re.findall(r'\d\.\d\s*[–-]\s*\d\.\d', A))
check('动画 skill：表演只写视线、一个表情变化、一个身体反应', 'one change of expression' in A and 'one body reaction' in A)
R = skillbook.load(skillbook.REVISION)
check('改写 skill：示例不用秒级时间码，可以删掉失效句子', not re.search(r'\d\.\d\s*[–-]\s*\d\.\d\s*s', R) and 'delete' in R.lower(), re.findall(r'\d\.\d\s*[–-]\s*\d\.\d\s*s', R))
C = skillbook.load(skillbook.CINEMA)
check('摄影 skill：不再要求 km/h、Kelvin、mm 必写', not re.search(r'km/h|Kelvin', C) and 'optional' in C)
TR = skillbook.load(skillbook.TRANSITIONS)
check('转场 skill：不再用 km/h、Kelvin', not re.search(r'km/h|Kelvin', TR), re.findall(r'.{30}(?:km/h|Kelvin).{10}', TR))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

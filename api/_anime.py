"""动画故事：一句故事 → AI 从素材库挑角色和衣服、写分镜 → 画分镜图 → 每张图变成一个镜头 → 拼成片。
Vercel 和本机共用：这里只核对、报价、改任务记录、排队；写故事、画图、生成都由 Mac 做（见 ../animator.py）。

和照片视频共用 MyVideoJob（params.mode='anime'），状态：
plan_queued → planning → planned（看分镜）→ draw_queued → drawing → drawn（看分镜图）→ queued → … → done（之后的单镜重做、变清晰沿用原来的）

素材库约定（按名字认，不写死是谁）：固定分区「角色」（以前叫「卡通人物」，打开时自动改名）；图片叫「角色_画风_说明」，例如「小明_C_正面」「小明_C_校服」（「小明 C 手绘 正面」也认）。
有「角色_画风_正面」的就是一个角色；「…合照_画风」用来定身高比例；文字素材「角色说明」是每个人的固定特征。
"""
import json, math, re, time, uuid
from _core import TOOLS, MUSIC_USD, locks_end, per_second_usd, review_usd
from _redo import take_dur

ROOT_NAME, NOTES_NAME = '角色', '角色说明'   # 素材库固定分区「角色」（2026-12-20 前叫「卡通人物」）
SCENE_ROOT = '场景'
STYLES = {'C': '手绘', 'A': '精致 3D'}
SHEETS = r'(\d*(转面图|表情图|脸部特写|动作图|细节图|耳朵尾巴情绪|和家人互动|细节与道具)|正面|侧面|透明底|.*总览)'
MAX_SHOTS, SEC = 15, (3, 10)   # 一镜最短 3 秒（可灵最短 3 秒；Muse、Seedance 报价时按 4 秒算）
BEAT_SEC = (3, 6)   # 按节拍定镜头时每镜的常用长度
SPEECH_CPS, SPEECH_PAD = 3.3, 0.3   # 配音语速（字/秒）和开口前后的空白，见 _need
MAX_EXTRAS = 3   # 每镜最多几个素材库以外的配角
UNCHECKED = 'AI 这次没能检查这张图，请自己看一眼（人数、长相、衣服）'   # 检查出错时记成一处问题，animator 也用
MAX_VERSIONS = 6
IMG_USD, CHECK_USD, WRITE_USD, DIRECT_USD = 0.075, 0.012, 0.6, 0.45   # 一张分镜图、检查一张、写故事、写 13 镜的英文动作提示词
VOICE_USD = 0.002   # 一句配音（Gemini 2.5 Pro TTS，2026-12-19 实测 $0.0005–0.0013）
# 可选的声音：键存在分镜里；(Gemini 音色, 给模型的默认说明, 页面上的名字)
VOICES = {'girl_small': ('Leda', 'a bright, lively nine-year-old girl', '小女孩'), 'girl_teen': ('Aoede', 'a calm, clever thirteen-year-old girl', '少女'),
          'mum': ('Sulafat', 'a warm, brisk mother in her forties', '妈妈'), 'woman': ('Kore', 'a clear, confident woman', '女声'),
          'dad': ('Puck', 'a cheerful, slightly goofy father in his forties', '爸爸'), 'man': ('Charon', 'a steady, warm man', '男声'),
          'boy': ('Zephyr', 'an energetic ten-year-old boy', '小男孩'), 'grandma': ('Gacrux', 'a kind grandmother', '奶奶'), 'grandpa': ('Algieba', 'a slow, kind grandfather', '爷爷')}
SFX = ('叮', '啵', '嗖', '咚', '弹簧', '咔嚓', '快门', '踮脚', '悬疑')   # 本机合成，见 ../sound.py；素材库「音效」文件夹里同名音频会代替它
SFX_ROOT = '音效'
MAX_SCENES = 3
MAX_POOL = 40    # 最多给 AI 挑的素材库场景数（新的优先）
SCENE_MODES = ('auto', 'pick', 'new')   # auto 默认：AI 按故事从素材库挑；pick 用户自己选；new 全部新画
MAX_ITEMS = 3   # 最多给几样关键道具画定稿图
SIZES = ('大特写', '特写', '近景', '中景', '全景', '远景')
BUSY = ('plan_queued', 'planning', 'draw_queued', 'drawing', 'queued', 'claimed', 'running', 'redo_queued', 'redoing')


# ---------------- 从素材库认角色 ----------------
def roster(lib, style, thumbs=False):
    """{chars: {名字: {front, side, turn, face, outfits: {衣服: 素材编号}}}, lineup, notes}。素材库里没有角色就报错。"""
    if style not in STYLES:
        raise ValueError('画风只能选手绘或精致 3D')
    from _library import ensure_sections, _tree
    fs = ensure_sections(lib); root = next((f['id'] for f in fs if f['name'] == ROOT_NAME and not f['parent']), None)
    if not root:
        raise ValueError(f'素材库里还没有「{ROOT_NAME}」文件夹')
    inside = set(_tree(fs, root))
    rows, _ = lib.q("SELECT id, folder, kind, name, " + ('thumb, ' if thumbs else '') + "text, created FROM MyVideoAsset WHERE deleted IS NULL AND status='ready' "
                    "AND kind IN ('image','prompt') ORDER BY created", [])
    rows = [r for r in rows if r['folder'] in inside]
    chars, lineup, notes = {}, [], ''
    tagged = []
    for r in rows:
        if r['kind'] == 'prompt':
            if r['name'] == NOTES_NAME:
                notes = r['text'] or ''
            continue
        m = re.fullmatch(rf'(.+合照)[ _]{style}(?:[ _](?:精致3D|手绘))?', r['name'])
        if m:
            lineup.append(r); continue
        m = re.fullmatch(rf'([^_ ]+)[ _]{style}(?:[ _](?:精致3D|手绘))?[ _](.+)', r['name'])
        if m:
            tagged.append((m.group(1), m.group(2), r))
    for who, what, r in tagged:
        if what == '正面':
            chars[who] = dict(front=r['id'], outfits={}, **({'thumb': r['thumb']} if thumbs else {}))
    for who, what, r in tagged:
        c = chars.get(who)
        if not c:
            continue
        for key, word in (('side', '侧面'), ('turn', '转面图'), ('face', '脸部特写')):
            if what.endswith(word):
                c[key] = r['id']
        if not re.fullmatch(SHEETS, what):
            c['outfits'][what] = r['id']
    if not chars:
        raise ValueError(f'素材库「{ROOT_NAME}」里还没有{STYLES[style]}画风的角色正面图')
    sroot = next((f['id'] for f in fs if f['name'] == SFX_ROOT and not f['parent']), None); sfx = {}
    if sroot:
        for x in lib.q("SELECT id, name FROM MyVideoAsset WHERE deleted IS NULL AND status='ready' AND kind='audio' AND folder=? ORDER BY created", [sroot])[0]:
            sfx[x['name'][:12]] = x['id']
    best = max(lineup, key=lambda r: (sum(1 for _ in re.findall('五|全家', r['name'])), float(r['created'])), default=None)   # 人最全的那张
    return dict(chars=chars, lineup=best['id'] if best else None, notes=notes[:4000], sfx=sfx)


def scene_name(name):
    """「小区大门 A 精致3D」→ ('小区大门', 'A')；没写画风的两种画风都能用 → (原名, '')。"""
    m = re.fullmatch(r'(.+?)[ _]([AC])(?:[ _](?:精致 ?3D|手绘))?', name.strip())
    return (m.group(1).strip(), m.group(2)) if m else (name, '')


def scenes(lib, thumbs=False, style=None):
    """素材库「场景」分区（含子文件夹）里的图片：做动画时直接用，不用 AI 再画。给了 style 就只要这个画风和没写画风的。"""
    from _library import ensure_sections, _tree
    fs = ensure_sections(lib); root = next((f['id'] for f in fs if f['name'] == SCENE_ROOT and not f['parent']), None)
    inside = set(_tree(fs, root)) if root else set()
    rows, _ = lib.q("SELECT id, folder, name, note, " + ('thumb, ' if thumbs else '') + "created FROM MyVideoAsset WHERE deleted IS NULL AND status='ready' "
                    "AND kind='image' ORDER BY created", [])
    return [dict(id=r['id'], name=n, note=r.get('note') or '', **({'thumb': r['thumb']} if thumbs else {})) for r in rows if r['folder'] in inside
            for n, st in [scene_name(r['name'])] if not style or st in ('', style)]


def choices(r):
    return dict(voices={k: v[2] for k, v in VOICES.items()}, sfx=list(SFX) + [k for k in r.get('sfx') or {} if k not in SFX])


def cast_view(lib, style):
    """给页面看的角色表。"""
    r = roster(lib, style, thumbs=True)
    return dict(style=style, chars=[dict(name=k, thumb=v.get('thumb'), outfits=sorted(v['outfits'])) for k, v in r['chars'].items()],
                scenes=scenes(lib, thumbs=True, style=style), **choices(r))


# ---------------- 新建 ----------------
def _story(req):
    s = str(req.get('story') or '').strip()
    if not s:
        raise ValueError('先写一句故事')
    return s[:2000]


def new_job(req, db, lib):
    story = _story(req); style = req.get('style') or 'C'
    ros = roster(lib, style)
    want = [x for x in req.get('who') or [] if x in ros['chars']]
    pick = [str(x) for x in req.get('scenes') or []][:MAX_SCENES]
    mode = req.get('scene_mode') if req.get('scene_mode') in SCENE_MODES else 'pick' if pick else 'auto'
    have = {s['id']: s for s in scenes(lib, style=style)}
    if mode != 'pick':
        pick = []
    elif not pick:
        raise ValueError('先点选要用的场景；想让 AI 挑就切回「自动选」')
    if any(x not in have for x in pick):
        raise ValueError('选的场景不在素材库「场景」里了，请刷新再选')
    rest = [x for x in reversed(list(have)) if x not in pick][:MAX_POOL]
    every = [dict(have[x], note=have[x]['note'][:300], loc=f'S{i + 1}') for i, x in enumerate(pick + rest)]
    if pick:
        ros['scenes'] = every[:len(pick)]
    if rest:
        ros['scene_pool'] = every[len(pick):]   # 没被点选的也带上：自动模式由 AI 挑；看分镜时用户可以换成其中任何一个
    dur = max(8, min(60, int(req.get('duration') or 30)))
    ratio = req.get('ratio') if req.get('ratio') in ('16:9', '9:16') else '16:9'
    tools = _tools_of(req)
    params = dict(mode='anime', scene_mode=mode, style_key=style, duration=dur, ratio=ratio, who=want, roster=ros, n_images=0, sound='music', audio=False, resolution='720p', count=1, tools=tools)
    return _insert(db, 'plan_queued', story, params)


def _tools_of(req):
    """请求里先选好的视频模型（tools 列表或 tool 一个），不认识的去掉。"""
    got = req.get('tools') if isinstance(req.get('tools'), list) else [req['tool']] if req.get('tool') else []
    return [x for x in dict.fromkeys(str(t) for t in got) if x in TOOLS]


def wants_ends(p):
    """要不要画结束画面：还没选模型，或者选的模型里有收尾帧的。都不收（Muse）就不画、不收钱。"""
    tools = p.get('tools') or []
    return not tools or any(locks_end(t) for t in tools)


def _stale(p):
    if p.get('animatic'):
        p['animatic']['stale'] = True


def _one_shot(p, i):
    p = json.loads(json.dumps(p)); sb = p['storyboard']; s = sb['shots'][i]
    sb.update(shots=[dict(s, fade=False)], title=f'{sb["title"]} · 试拍第 {i + 1} 镜'[:40], warns=[]); p['frames'] = [p['frames'][i]]
    p['ends'] = {'0': p['ends'][str(i)]} if (p.get('ends') or {}).get(str(i)) else {}; p['trial'] = i
    return p


def _insert(db, status, story, params, tasks=()):
    jid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]; now = time.time()
    db.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks, request_url) VALUES (?,?,?,?,?,?,?,?)',
         [jid, now, now, status, story, json.dumps(params, ensure_ascii=False), json.dumps(list(tasks), ensure_ascii=False), None])
    return dict(id=jid, created=now, updated=now, status=status, prompt=story, params=params, tasks=list(tasks), error=None)


# ---------------- 分镜核对 ----------------
_t = lambda v, n: re.sub(r'\s+', ' ', str(v or '')).strip()[:n]


def _speech(line):
    m = re.match(r'\s*([^：:]{1,8})[：:]\s*(.+)$', line or '')
    return (m.group(1).strip(), m.group(2).strip()) if m else ('', '')


def spoken(line):
    """字幕里真正念出来的那句（去掉「谁：」）；没有写是谁说的就不念。"""
    return _speech(line)[1]


def speakers(sb, s):
    """这句话由谁念。写的是角色名就是那个人；写「全家」「大家」就是在场所有会说话的人，被喊的那个人除外。"""
    who, text = _speech(s['line']); voiced = [c['name'] for c in sb['cast'] if c.get('voice')]
    if who in voiced:
        return [who]
    if not text or not re.search('全家|大家|一起|所有人|众人|全体|合', who):   # 旁白、不在名单里的人：不念
        return []
    bare = re.sub(r'\W|_|一', '', text)
    return [n for n in voiced if n in s['who'] and n not in bare][:5]


def patch(s, upd):
    """改一镜的内容。动作、出场的人或结束画面的文字变了，原来判断的「最后还有谁在画面里」就作废，画图时重新按文字判断。"""
    new = dict(s, **upd)
    if any(str(new.get(k) or '').strip() != str(s.get(k) or '').strip() for k in ('action', 'end')) or list(new['who']) != list(s['who']) or list(new.get('extras') or []) != list(s.get('extras') or []):
        new.pop('end_who', None)
    return new


def items_in(sb, s, last=False):
    """这一镜的画面里看得见哪几样关键道具。last=True：到结束那一刻为止出现过的都算。"""
    text = s['frame'] + (s['action'] + (s.get('end') or '') if last else '')
    return [x for x in sb.get('items') or [] if x['name'] in (s.get('items') or []) or x['name'] in text]


def to_draw(sb):
    """除了每一镜，还要画几张底图：没有现成图的场景 + 关键道具。"""
    return sum(1 for x in sb['locs'] if not x.get('asset')) + len(sb.get('items') or [])


def _size(s):
    return next((z for z in SIZES if z in s['cam'] + s['frame'][:12]), None)


LEFT = r'[^，。；]{0,14}(走出|离开|走远|跑出|出画|跑开|走开|退出|走掉|牵走|带走)'


def missing_people(sb):
    """换镜时凭空不见的人：[(第几镜, [名字])]。全景、远景：这个场景里出过场的都要有交代；中景：上一镜还在的（含配角）要有交代。
    算有交代：这一镜拍到了，或 frame / action 提到了他，或前面写了他离开。近景、特写只拍一部分人，不算。"""
    out, seen, shots = [], [], sb['shots']; key = lambda w, ex: w[-2:] if ex else w   # 配角写的是一句外貌，按最后两个字（柴犬、路人）认
    for i, s in enumerate(shots):
        prev = shots[i - 1] if i else None
        if not prev or s['loc'] != prev['loc'] or s.get('fade'):
            seen = []; prev = None
        size = _size(s); text = s['frame'] + s['action']; pool = []
        if prev and size in ('全景', '远景'):
            pool = list(seen)
        elif prev and size == '中景':
            stay = prev['end_who'] if isinstance(prev.get('end_who'), list) else prev['who']
            pool = [x for x in [(w, False) for w in stay] + [(w, True) for w in prev.get('extras') or []] if x in seen]   # 上一镜里写了离开的已经不在 seen
        here = set(s['who']) | set(s.get('extras') or [])
        gone = [key(w, ex) for w, ex in pool if w not in here and key(w, ex) not in text]
        if gone:
            out.append((i, list(dict.fromkeys(gone))))
        seen += [x for x in [(w, False) for w in s['who']] + [(w, True) for w in s.get('extras') or []] if x not in seen]
        left = lambda w, ex: re.search(re.escape(key(w, ex)) + LEFT, s['action'])
        seen = [x for x in seen if not left(*x)]
    return out


def notes_of(sb):
    """分镜自查（不花钱）：专业分镜师会挑出来的毛病，只提醒，不拦。"""
    out = []; shots = sb['shots']
    size = _size
    for i, (a, b) in enumerate(zip(shots, shots[1:])):
        if size(a) and size(a) == size(b) and a['loc'] == b['loc'] and a['who'] == b['who']:
            out.append(f'第 {i + 1}、{i + 2} 镜景别一样（{size(a)}）、人也一样，切过去会像跳了一下')
    crowd = [str(i + 1) for i, s in enumerate(shots) if len(s['who']) >= 4]
    if len(shots) >= 4 and len(crowd) * 3 > len(shots):
        out.append(f'四个以上角色同框的镜头偏多（第 {"、".join(crowd)} 镜），人越多越容易变样')
    for i, s in enumerate(shots):
        who, text = _speech(s['line'])
        if text and who in {c['name'] for c in sb['cast']} and who not in s['who']:
            out.append(f'第 {i + 1} 镜说话的{who}不在画面里，会变成画外音')
    for i, w in missing_people(sb):
        out.append(f'第 {i + 1} 镜是{_size(shots[i])}，前面在场的{"、".join(w)}没有交代，会像凭空消失；把人写进来，或者写一句他们去了哪')
    if len(shots) >= 5 and sum(s['sec'] for s in shots) / len(shots) > 7:
        out.append('平均每镜超过 7 秒，节奏会偏慢')
    if sb.get('plot_unchecked'):
        out.insert(0, '情节核对没做成：请自己对一下故事里的每件事分镜里都演出来了')
    return out[:6]


def notes_for(notes, who, names):
    """「角色说明」里这几个人的固定特征。按段落认：一行以角色名开头就是这个人的，下面缩进或「-」开头的续行也算他的；
    不以任何角色名开头的（身高、全家通用）都给。没出场的人的整段不给。"""
    out, owner = [], None
    for l in (notes or '').splitlines():
        t = l.strip()
        if not t:
            continue
        name = next((n for n in sorted(names, key=len, reverse=True) if t.startswith(n)), None)
        if name:
            owner = name
        elif not (l[:1].isspace() or t[:1] in '-·•*') or owner is None:
            owner = ''
        if owner == '' or owner in who:
            out.append(t)
    return '\n'.join(out)


def _need(line):
    """把这句台词说完要几秒。按配音实测定（2026-12-22 量了 19 句：平均每秒 3.4 字，带语气的慢到 2.2 字；
    开口前后还有约 0.3 秒空白）：每秒按 3.3 字算、再加 0.3 秒，宁可镜头长一点，也别让台词说到下一镜。"""
    text = spoken(line)
    return len(re.sub(r'\W|_', '', text)) / SPEECH_CPS + SPEECH_PAD if text else 0


def shot_floor(tools):
    """选好的视频模型一段最短几秒（Muse、Seedance、Veo 是 4 秒）：每镜至少这么长，动作和台词按片子里真实的长度排。
    2026-12-22：分镜写 3 秒、Muse 出 4 秒，动作 3 秒做完就停着等，剪掉停帧后接缝一停一动。没选模型按 BEAT_SEC。"""
    return max([BEAT_SEC[0]] + [take_dur(t, 0) for t in tools or [] if t in TOOLS])


def floor_shots(sb, tools):
    """每镜秒数补到所选模型的最短时长（只加不减）；台词时刻不动。返回新分镜。"""
    lo = shot_floor(tools)
    return dict(sb, shots=[dict(s, sec=max(s['sec'], lo)) for s in sb['shots']]) if any(s['sec'] < lo for s in sb['shots']) else sb


def fit(shots, total, lo=BEAT_SEC[0], hi=BEAT_SEC[1]):
    """按节拍写出来的镜头，秒数凑到用户选的总时长；镜头一个不删。返回 (每镜秒数, 建议总秒数或 None)。
    先压到每镜 lo 秒（台词说得完为准）；还放不下就照最短的给，并建议加到多少秒。不够长先拉到 hi 秒，再拉到 SEC 上限。"""
    low = [max(lo, math.ceil(_need(s.get('line')) + .7)) for s in shots]
    secs = [max(m, min(SEC[1], int(round(float(s.get('sec') or 5))))) for s, m in zip(shots, low)]
    if sum(low) >= total:
        need = sum(low)
        return low, (min(60, int(math.ceil(need / 5.0) * 5)) if need > total else None)
    while sum(secs) > total:   # 从最长的镜头开始一秒一秒地减
        k = max((i for i in range(len(secs)) if secs[i] > low[i]), key=lambda i: secs[i] - low[i])
        secs[k] -= 1
    for top in (hi, SEC[1]):   # 从最短的开始加，先加到常用长度，还不够再加到上限
        while sum(secs) < total and any(x < top for x in secs):
            k = min((i for i in range(len(secs)) if secs[i] < top), key=lambda i: secs[i]); secs[k] += 1
    return secs, None


def clean(sb, ros):
    """AI 写的、页面改过的分镜都过这里：角色、衣服、场景必须真的存在；镜头数和秒数在范围内。"""
    chars = ros['chars']; out = dict(title=_t(sb.get('title'), 40), style=_t(sb.get('style'), 300), props=_t(sb.get('props'), 600),
                                     music=_t(sb.get('music'), 300), music_zh=_t(sb.get('music_zh'), 200), photos=[])
    locs = {}; lib_scenes = {s['loc']: s for s in (ros.get('scenes') or []) + (ros.get('scene_pool') or [])}
    for x in (sb.get('locs') or [])[:4]:
        k = _t(x.get('id'), 8)
        s = lib_scenes.get(k)
        if s:   # 素材库里选好的场景：直接用那张图，不再画
            locs[k] = dict(id=k, name=s['name'][:30], desc=_t(x.get('desc'), 600) or _t(s.get('note'), 600) or s['name'], asset=s['id'])
        elif k and _t(x.get('desc'), 10):
            locs[k] = dict(id=k, name=_t(x.get('name'), 30) or k, desc=_t(x.get('desc'), 600))
    if not locs:
        raise ValueError('分镜里没有写场景')
    out['items'] = []
    for x in sb.get('items') or []:   # 关键道具：先画一张定稿图，每一镜照着画；编号 P1、P2… 定了就不变，图存在 plates 里
        name, desc = _t(x.get('name'), 12), _t(x.get('desc'), 300)
        if not name or not desc or len(out['items']) >= MAX_ITEMS or name in [y['name'] for y in out['items']]:
            continue
        have = {y['id'] for y in out['items']} | {y.get('id') for y in sb['items'] if y is not x}; k = x.get('id')
        if not re.fullmatch(r'P\d', str(k or '')) or k in {y['id'] for y in out['items']}:
            k = next(f'P{n}' for n in range(1, 10) if f'P{n}' not in have)
        out['items'].append(dict(id=k, name=name, desc=desc))
    names = [x['name'] for x in out['items']]
    shots = []
    for x in sb.get('shots') or []:
        frame, action = _t(x.get('frame'), 500), _t(x.get('action'), 500)
        if not frame and not action:
            continue
        who = []
        for w in x.get('who') or []:
            if w in chars and w not in who:
                who.append(w)
        loc = x.get('loc') if x.get('loc') in locs else next(iter(locs))
        line = _t(x.get('line'), 40); text = spoken(line); talk = _need(line)
        need = math.ceil(talk + .7) if text else 0   # 镜头至少够把台词说完（语速见 _need）
        sec = max(SEC[0], min(SEC[1], max(need, int(round(float(x.get('sec') or 5))))))
        extras = [e for e in (_t(e, 30) for e in (x.get('extras') or []) if isinstance(e, str)) if e][:MAX_EXTRAS]
        timing = {}
        if text:   # 台词时刻：从这一镜开头算第几秒开口。没写就放在主要动作之后；太晚就往前挪到能说完
            try:
                at = float(x.get('line_at'))
            except (TypeError, ValueError):
                at = sec * .45
            timing['line_at'] = math.floor(max(0.0, min(at, sec - talk - .2)) * 10) / 10
        sfx = []
        for e in (x.get('sfx') or [])[:3]:
            if isinstance(e, dict) and (e.get('name') in SFX or e.get('name') in (ros.get('sfx') or {})):
                sfx.append(dict(name=e['name'], at=round(max(0, min(sec - .2, float(e.get('at') or 0))), 1)))
        shots.append(dict(sec=sec, loc=loc, who=who, extras=extras, frame=frame or action, action=action or frame,
                          cam=_t(x.get('cam'), 120), line=line, **timing,
                          end=_t(x.get('end'), 400), **({'end_who': [w for w in who if w in x['end_who']]} if _t(x.get('end'), 400) and isinstance(x.get('end_who'), list) else {}),
                          items=[n for n in names if n in (x.get('items') or [])], tone=_t(x.get('tone'), 60), sfx=sfx, fade=bool(x.get('fade')) and bool(shots)))
    if not shots:
        raise ValueError('分镜里没有镜头')
    if len(shots) > MAX_SHOTS:
        raise ValueError(f'最多 {MAX_SHOTS} 个镜头，现在有 {len(shots)} 个')
    used = [w for w in chars if any(w in s['who'] for s in shots)]
    given = {c.get('name'): c for c in sb.get('cast') or [] if isinstance(c, dict)}
    talk = {_speech(s['line'])[0] for s in shots}; free = [v for v in ('girl_teen', 'girl_small', 'mum', 'dad', 'woman', 'man')]
    out['cast'] = []
    for w in used:
        g = given.get(w, {}); v = g.get('voice') if g.get('voice') in VOICES else ''
        if not v and w in talk and 'voice' not in g:   # 说话却没挑声音：名字能对上就用那个，否则拿一个没用过的
            v = next((k for k, x in VOICES.items() if x[2] == w), None) or next((k for k in free if k not in {c['voice'] for c in out['cast']}), 'woman')
        out['cast'].append(dict(name=w, outfit=g.get('outfit') if g.get('outfit') in chars[w]['outfits'] else '', voice=v, how=_t(g.get('how'), 80)))   # outfit '' = 定稿的平常衣服；voice '' = 不说话
    out['locs'] = [v for k, v in locs.items() if any(s['loc'] == k for s in shots)]; out['shots'] = shots
    out['beats'] = [_t(b, 80) for b in sb.get('beats') or [] if isinstance(b, str) and _t(b, 80)][:20]   # 写分镜时先列的节拍
    plot = []
    for e in sb.get('plot') or []:   # 情节核对：用户故事里的每件事（谁、做什么、对谁）分镜里演出来没有
        if isinstance(e, dict) and _t(e.get('does'), 80):
            plot.append(dict(who=_t(e.get('who'), 20), does=_t(e.get('does'), 80), to=_t(e.get('to'), 30), ok=bool(e.get('ok')),
                             shots=[int(n) for n in e.get('shots') or [] if str(n).isdigit()][:6]))
    out['plot'] = plot[:12]; out['plot_missing'] = [_t(m, 120) for m in sb.get('plot_missing') or [] if _t(m, 120)][:12]
    if sb.get('plot_unchecked'):
        out['plot_unchecked'] = True
    if isinstance(sb.get('need_sec'), (int, float)) and sb['need_sec'] > 0:
        out['need_sec'] = int(sb['need_sec'])
    out['warns'] = notes_of(out)
    return out


def draw_usd(n_shots, n_locs=0):
    """n_shots 含结束画面。"""
    return round((n_shots + n_locs) * (IMG_USD + CHECK_USD), 2)


def n_ends(sb):
    return sum(1 for s in sb['shots'] if s.get('end'))


def open_problems(p, only=None, ends=True):
    """还在用的分镜图上没解决的问题：[「第 2 镜：…」]。only=第几镜（单镜试拍只看这一镜）；ends=False：模型不收结束画面，不看它们。花视频的钱之前用它拦一下。"""
    out = []
    for i, f in enumerate(p.get('frames') or []):
        if only is not None and i != only:
            continue
        for what, g in (('', f), (' 结束画面', (p.get('ends') or {}).get(str(i)) if ends else None)):
            v = chosen(g)
            if v and (v.get('problems') or []):
                out.append(f'第 {i + 1} 镜{what}：' + '；'.join(v['problems']))
    return out


def ends_of(p):
    """[(第几镜, 用的那张结束画面)]，按镜头顺序；它们排在首帧图后面交给视频模型。"""
    return [(i, chosen(p['ends'][str(i)])) for i in range(len(p['storyboard']['shots'])) if chosen((p.get('ends') or {}).get(str(i)))]


def animatic_usd(p):
    n = sum(len(speakers(p['storyboard'], s)) for s in p['storyboard']['shots'] if spoken(s['line']))
    return round(MUSIC_USD + n * VOICE_USD + .005, 2)


def chosen(f):
    """这一镜现在用哪张图；没有就 None。"""
    vs = (f or {}).get('v') or []; k = (f or {}).get('pick', 0)
    return vs[k] if 0 <= k < len(vs) else None


# ---------------- 报价和建任务 ----------------
def chained(shots, i):
    """这一镜要不要用上一镜视频真实的最后一帧接：同一个场景、不是黑场进来的。"""
    return i > 0 and shots[i]['loc'] == shots[i - 1]['loc'] and not shots[i].get('fade')


def video_plan(params, req):
    tool = req.get('tool')
    if tool not in TOOLS:
        raise ValueError('先选视频模型')
    cap = TOOLS[tool]; res = req.get('resolution') or '720p'
    if cap['res'] is None:
        res = '模型默认'
    elif res not in cap['res']:
        res = cap['res'][0]
    shots = params['storyboard']['shots']; secs = [take_dur(tool, s['sec']) for s in shots]; total = sum(secs)
    sound = 'silent' if req.get('sound') == 'silent' else 'music'
    video = per_second_usd(tool, res if cap['res'] else '1080p', False) * total
    music = MUSIC_USD if sound == 'music' else 0
    voice = req.get('voice', True) is not False
    talk = sum(len(speakers(params['storyboard'], s)) for s in shots if spoken(s['line'])) * VOICE_USD if voice else 0
    chain = sum(chained(shots, i) for i in range(len(shots)))   # 每个同场景接缝多画、多检查一张
    usd = round(video + chain * (IMG_USD + CHECK_USD) + DIRECT_USD * (.25 + .75 * min(1, len(shots) / 13)) + music + talk + review_usd(total), 2)
    return dict(tool=tool, name=cap['name'], resolution=res, secs=secs, duration=total, sound=sound, voice=voice, ends=len(ends_of(params)) if locks_end(tool) else 0, chain=chain, video_usd=round(video, 2), usd=usd)


def _tasks(params, q, subs, title=False, twos=False):
    shots = params['storyboard']['shots']; n = len(shots)
    last = {i: n + k for k, (i, _) in enumerate(ends_of(params))} if locks_end(q['tool']) else {}   # 只收首帧的模型（Muse）不给结束画面
    segs = [dict(i=i, first=i, last=last.get(i), duration=d, key=f'{i}-{last.get(i)}', status='queued', beat=s['action'] + (f'（{s["line"]}）' if s['line'] else ''), **({'chain': True} if chained(shots, i) else {}))
            for i, (s, d) in enumerate(zip(shots, q['secs']))]
    return [dict(tool=q['tool'], name=q['name'], n=1, resolution=q['resolution'], duration=q['duration'], ratio=params['ratio'], ratio_req=params['ratio'], audio=False,
                 scope=False, anime=True, subs=[s['line'] for s in shots] if subs else [],
                 title=params['storyboard']['title'] if title else '', twos=twos, fades=[i for i, s in enumerate(shots) if s.get('fade')], notes=[], usd_est=q['video_usd'], status='queued',
                 style=params['storyboard'].get('style'), segs=segs)]


# ---------------- 操作 ----------------
def _expect(req, usd):
    if req.get('expect') is not None and abs(float(req['expect']) - usd) > 0.011:
        raise ValueError(f'价格有变化（现在是 ${usd}），没有提交，请再确认一次')


def act(db, req, max_usd):
    """op：replan 重写分镜 / draw 开始画分镜图 / redraw 重画几镜、场景或结束画面 / edit 改动作台词音效声音 / pick 换用某个版本 /
    animatic 做动态样片 / only=第几镜 配合 quote、make 单镜试拍 / quote 视频报价 / make 生成视频 / reopen 回到画面（失败的原地回去；做好的复制一份，原片不动）。
    每次都按原状态做条件更新：双击、两台手机同时点只会受理一次。"""
    from _mvqueue import job_row_to_dict
    jid, op = str(req.get('id') or ''), req.get('op')
    rows, _ = db.q('SELECT id, created, updated, status, prompt, params, tasks, error FROM MyVideoJob WHERE id=?', [jid])
    if not rows or json.loads(rows[0]['params']).get('mode') != 'anime':
        raise LookupError('找不到这个动画')
    job = job_row_to_dict(rows[0]); p = job['params']; st = job['status']; prompt = job['prompt']; tasks = job['tasks']
    if st in BUSY:
        raise PermissionError('上一步还在处理，等它做完')
    if op == 'replan':
        if st not in ('planned', 'plan_failed'):
            raise ValueError('已经开始画图了；要换故事请开始新动画')
        prompt = _story(req) if req.get('story') else prompt
        p['plan_note'] = _t(req.get('note'), 500); new = 'plan_queued'
    elif op == 'draw':
        if st not in ('planned', 'drawn') or not p.get('storyboard'):
            raise ValueError('分镜还没写好')
        if st == 'drawn':
            raise ValueError('已经画过了，请用「重画」')
        p['storyboard'] = sb = clean(req.get('storyboard') or p['storyboard'], p['roster'])
        if 'tools' in req or req.get('tool'):   # 先定视频模型再出图：都不收尾帧就不画结束画面
            p['tools'] = _tools_of(req)
        p['storyboard'] = sb = floor_shots(sb, p.get('tools'))
        ends = wants_ends(p)
        _expect(req, draw_usd(len(sb['shots']) + (n_ends(sb) if ends else 0), to_draw(sb)))
        p['frames'] = [dict(v=[], pick=0, status='todo') for _ in sb['shots']]; p['plates'] = {x['id']: dict(v=[], pick=0, status='todo') for x in sb['locs'] + sb['items']}
        p['ends'] = {str(i): dict(v=[], pick=0, status='todo') for i, s in enumerate(sb['shots']) if s['end'] and ends}; p.pop('animatic', None)
        p['duration'] = sum(s['sec'] for s in sb['shots']); new = 'draw_queued'
    elif op == 'redraw':
        if st != 'drawn':
            raise ValueError('分镜图还没画好')
        items = req.get('items') or []
        if not items:
            raise ValueError('先选要重画的镜头')
        sb = p['storyboard']; cost = 0
        for x in items:
            if x.get('loc'):
                f = p['plates'].get(x['loc']); what = '这个场景'
            elif x.get('end') is not None:   # 这一镜的结束画面（没有就新加一张）
                i = x['end']
                if type(i) is not int or not 0 <= i < len(sb['shots']):
                    raise LookupError('找不到这一镜')
                if not chosen(p['frames'][i]):
                    raise ValueError(f'第 {i + 1} 镜的开始画面还没画好')
                if x.get('text'):
                    sb = p['storyboard'] = clean(dict(sb, shots=[patch(s, {'end': x['text']} if n == i else {}) for n, s in enumerate(sb['shots'])]), p['roster'])
                if not sb['shots'][i]['end']:
                    raise ValueError('先写结束的画面')
                f = p.setdefault('ends', {}).setdefault(str(i), dict(v=[], pick=0, status='todo')); what = f'第 {i + 1} 镜的结束画面'
            else:
                i = x.get('i')
                if type(i) is not int or not 0 <= i < len(sb['shots']):
                    raise LookupError('找不到这一镜')
                f = p['frames'][i]; what = f'第 {i + 1} 镜'; old = {k: sb['shots'][i].get(k) or [] for k in ('frame', 'who', 'extras')}
                if isinstance(x.get('shot'), dict):   # 画面、动作、台词、出场的人都可以在这里改
                    test = dict(sb, shots=[patch(s, {k: x['shot'][k] for k in ('frame', 'action', 'line', 'line_at', 'who', 'extras', 'sec', 'cam', 'tone', 'sfx') if k in x['shot']} if n == i else {}) for n, s in enumerate(sb['shots'])])
                    sb = p['storyboard'] = clean(test, p['roster'])
            if not f:
                raise LookupError('找不到这个场景或道具')
            if not x.get('loc') and x.get('end') is None:   # 只写了意见、画面内容没变：在上一版上改，别处不动；内容变了就重新画
                f['touch'] = bool(_t(x.get('note'), 400)) and all((sb['shots'][i].get(k) or []) == v for k, v in old.items())
                e = (p.get('ends') or {}).get(str(i))
                if e and not any(y.get('end') == i for y in items) and len(e['v']) < MAX_VERSIONS:   # 开始画面变了，结束画面跟着重画，免得前后对不上
                    e.update(status='todo', note='', error=None); cost += 1
            if len(f['v']) >= MAX_VERSIONS:
                raise ValueError(f'{what}已经有 {MAX_VERSIONS} 版，到上限了')
            f.update(status='todo', note=_t(x.get('note'), 400), error=None); cost += 1
        _expect(req, draw_usd(cost)); _stale(p); new = 'draw_queued'
    elif op == 'edit':   # 只改动作、台词、秒数、音效、声音，不用重画
        if st != 'drawn':
            raise ValueError('分镜图还没画好')
        sb = p['storyboard']
        if req.get('cast'):
            ch = {c.get('name'): {k: c[k] for k in ('voice', 'how') if k in c} for c in req['cast'] if isinstance(c, dict)}
            sb = dict(sb, cast=[dict(c, **ch.get(c['name'], {})) for c in sb['cast']])
        if req.get('shot') is not None:
            i, sh = req.get('i'), req['shot']
            if type(i) is not int or not 0 <= i < len(sb['shots']):
                raise LookupError('找不到这一镜')
            sb = dict(sb, shots=[patch(x, {k: sh[k] for k in ('action', 'line', 'line_at', 'sec', 'tone', 'sfx', 'fade', 'end') if k in sh and (k != 'end' or not sh[k])} if n == i else {}) for n, x in enumerate(sb['shots'])])
            if 'end' in sh and not sh['end']:
                (p.get('ends') or {}).pop(str(i), None)
        p['storyboard'] = clean(sb, p['roster']); _stale(p)
        new = 'drawn'
    elif op == 'pick':
        f = p['plates'].get(req['loc']) if req.get('loc') else (p.get('ends') or {}).get(str(req['end'])) if req.get('end') is not None else (p.get('frames') or [])[int(req.get('i'))]
        if st != 'drawn' or not f or type(req.get('k')) is not int or not 0 <= req['k'] < len(f['v']):
            raise LookupError('找不到这个版本')
        f['pick'] = req['k']; _stale(p); new = 'drawn'
    elif op == 'animatic':   # 动态样片：分镜图按时间排好，配上台词、音效、音乐，先看节奏再花视频的钱
        if st != 'drawn' or any(not chosen(f) for f in p['frames']):
            raise ValueError('分镜图还没画好')
        _expect(req, animatic_usd(p)); p['want'] = 'animatic'; new = 'draw_queued'
    elif op == 'reopen':
        if st not in ('failed', 'done', 'needs_fix') or not p.get('frames'):
            raise ValueError('这个动画还不能回到画面')
        if st in ('done', 'needs_fix'):   # 出过片的（含 AI 检查待处理的）：复制一份，原片不动
            for k in ('ai_usage', 'est_usd'):   # 花费留在原来那条上
                p.pop(k, None)
            return _insert(db, 'drawn', prompt, p)
        tasks = []; new = 'drawn'
    elif op in ('quote', 'make'):
        if st != 'drawn':
            raise ValueError('分镜图还没画好')
        miss = [i + 1 for i, f in enumerate(p['frames']) if not chosen(f)]
        if miss:
            raise ValueError(f'第 {"、".join(map(str, miss))} 镜还没有图，先重画')
        if req.get('only') is not None:   # 单镜试拍：先花一镜的钱看模型行不行，原来的动画不动
            i = req['only']
            if type(i) is not int or not 0 <= i < len(p['frames']):
                raise LookupError('找不到这一镜')
            p = _one_shot(p, i)
        q = video_plan(p, req); bad = open_problems(job['params'], req.get('only'), locks_end(q['tool']))
        if q['usd'] > max_usd:
            raise ValueError(f'预估 ${q["usd"]} 超过单次上限 ${max_usd}')
        if op == 'quote':
            return dict(q, animatic_usd=animatic_usd(p), problems=bad)
        if bad and req.get('accept_problems') is not True:   # 检查查出来、自动改过一次还在的问题：花视频钱之前拦下，用户确认才继续
            raise ValueError(f'还有 {len(bad)} 张图有问题，确认不改再生成：' + '；'.join(bad)[:600])
        _expect(req, q['usd'])
        subs = req.get('subs', True) is not False
        p.update(tools=[q['tool']], resolution=q['resolution'], sound=q['sound'], audio=False, duration=q['duration'], n_images=len(q['secs']) + len(ends_of(p)), subs=subs,
                 est_usd=q['usd'], music=p['storyboard'].get('music') or None)
        p['voice'] = q['voice']
        # 分镜秒数改成这个模型真正出的长度（Muse 最短 4 秒、Veo 只有 4/6/8）：写动作提示词、排台词都按片子里的真实长度
        p['storyboard'] = dict(p['storyboard'], shots=[dict(s, sec=d) for s, d in zip(p['storyboard']['shots'], q['secs'])])
        tasks = _tasks(p, q, subs, bool(req.get('title')) and req.get('only') is None, bool(req.get('twos'))); new = 'queued'
        if req.get('only') is not None:
            for k in ('ai_usage', 'animatic'):
                p.pop(k, None)
            return _insert(db, 'queued', prompt, p, tasks)
    else:
        raise ValueError('不支持的操作')
    now = time.time()
    _, n = db.q('UPDATE MyVideoJob SET status=?, prompt=?, params=?, tasks=?, updated=?, error=NULL WHERE id=? AND status=? AND updated=?',
                [new, prompt, json.dumps(p, ensure_ascii=False), json.dumps(tasks, ensure_ascii=False), now, jid, st, rows[0]['updated']])
    if n != 1:
        raise PermissionError('刚刚有变化，请刷新后再试')
    return dict(job, status=new, prompt=prompt, params=p, tasks=tasks, updated=now, error=None)


def handle_post(req, db, lib, max_usd):
    return new_job(req, db, lib) if req.get('op') == 'new' else act(db, req, max_usd)

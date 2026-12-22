"""经验库：每次 AI 复核、每次重做后自动记下「哪个模型常出什么问题、哪种改法修好了」，以后写导演提示词时提前避开。
不花钱，用户不用管（简化版看不见）；专业版能看到全部条目，觉得不对的可以停用。

存在 MyVideoWorker 表 id='lessons' 那一行的 info 里（Mac 和手机都能读到，不新建表）。第 2 版结构：
  {"v": 2, "modes": {模式: {工具: {问题类型: 条目}}}}
  条目 = {hits: [[任务号, 段号, 时间, 严重 0/1]], clear: [[任务号, 时间, 通过 0/1]], eg: [最近 3 条问题],
          fix: [{text, job, at}], off, at, legacy: {n, high, at}（第 1 版留下的）}
- 去重：同一任务 + 同一段 + 同一类问题只记一次（试拍和成片、每轮重做都不重复计）
- 衰减：分数 = 每处问题（严重 3 分、一般 1 分）按半衰期 HALF_LIFE 衰减后相加；复核通过的片子没再出现这一类，减 CLEAN_W（也衰减）
- 门槛：至少 MIN_SHOW 部不同的片出现过、分数 ≥ MIN_SCORE、没被停用，才写进提示词；每个模型最多 TOP 条
- 写进提示词的只有类别 + 一句通用英文规则（RULES），不带某部片的具体例子、改法原文（那些只给页面看）
- 改法有效：记下改法之后、这一类最后一次出现之后，又有 ≥ PROVE 部别的片复核过且没再出现，才算有效
- 分模式：photo / anime 分开记；动画目前不读经验库（READ_MODES）
- 第 1 版的数据（按 12 类累计、重复计过数）读的时候自动迁到 photo 模式：旧计数整个只当「一部片」，停用状态、例子、改法保留
"""
import json, re, threading, time, uuid

ROW = 'lessons'
MIN_SHOW = 2        # 至少几部不同的片出现过才算经验
MIN_SCORE = 1.0     # 衰减后的分数至少多少
TOP = 3             # 每个模型最多提醒几条
KEEP = 3            # 例子、改法各留几条
HALF_LIFE = 14      # 天
CLEAN_W = .5        # 一部复核通过、没再出现这一类的片，减几分
PROVE = 2           # 改法之后几部片没再出现才算有效
MAX_HITS, MAX_CLEAR = 80, 40
READ_MODES = ('photo',)
PASS = ('good', 'minor')
USER = '你指出的'   # 用户自己写的问题没有类型，归到这一类
RULES = {   # 每类一句通用英文规则：只写怎么避免，不写某部片的具体内容
    '人物': "Keep every person's face, hairstyle, body shape and clothing identical to the reference photos for the whole shot; avoid fast head turns that hide and then reveal the face.",
    '肢体': 'Keep hands and limbs simple and mostly still or in slow, natural motion; avoid close-ups of fingers and complex hand gestures.',
    '物体': 'Keep every prop the same size, colour and count as in the reference photos; do not let objects appear, vanish or change shape.',
    '接缝': 'Start and end the shot on a pose and framing that match the neighbouring shots so the cut is seamless.',
    '画风': 'Hold one consistent visual style from start to finish; do not drift toward a different rendering style.',
    '剧情': 'Make the single key action clearly readable and complete it within the shot; do not add extra story beats.',
    '照片': 'Stay faithful to the reference photos: same people, place, colours and layout; do not invent new elements.',
    '文字': 'Avoid on-screen text, signs and letters; keep any existing text blurred or out of focus.',
    '构图': 'Keep the main subject fully inside the frame with balanced composition; never crop heads or leave large empty areas.',
    '景别': 'Vary shot size from the neighbouring shots and keep the camera distance steady within the shot.',
    '调色': 'Keep colour, exposure and white balance consistent with the reference photos and neighbouring shots.',
    '运镜': 'Use one simple, motivated camera move or a locked-off camera; no unmotivated zooms or drifting.',
    USER: 'The family has flagged details on this model before: keep people, props and small details exactly as in the reference photos.',
    '其他': 'Keep everything faithful to the reference photos and avoid sudden changes within the shot.',
}
_lock = threading.Lock()
_t = lambda s, n: re.sub(r'\s+', ' ', str(s or '')).strip()[:n]


def decay(age_s):
    return .5 ** (max(0.0, age_s) / (HALF_LIFE * 86400))


def rule(typ):
    return RULES.get(typ) or RULES['其他']


def _mode(mode):
    return 'anime' if mode == 'anime' else 'photo'


def _new():
    return {'hits': [], 'clear': [], 'eg': [], 'fix': [], 'off': False, 'at': 0}


def _from_v1(v):
    """第 1 版的一条：重复计过数，整个只当一部片（legacy），时间按最后一次。"""
    s = _new()
    s.update(eg=list(v.get('eg') or [])[:KEEP], off=bool(v.get('off')), at=v.get('at') or 0,
             fix=[{'text': str(z), 'job': None, 'at': v.get('at') or 0} for z in (v.get('fix') or [])[:KEEP] if z],
             legacy={'n': int(v.get('n') or 0), 'high': int(v.get('high') or 0), 'at': v.get('at') or 0})
    return s


def load(db):
    if db is None:
        return {'v': 2, 'modes': {}}
    try:
        rows, _ = db.q('SELECT info FROM MyVideoWorker WHERE id=?', [ROW])
        d = json.loads(rows[0]['info'] or '{}') if rows else {}
        if not isinstance(d, dict):
            d = {}
    except Exception:
        d = {}
    d.setdefault('modes', {})
    old = d.pop('tools', None)   # 第 1 版（或旧代码在迁移后又写进来的）：并进照片模式，已有的条目不覆盖
    if isinstance(old, dict):
        photo = d['modes'].setdefault('photo', {})
        for tool, types in old.items():
            for typ, v in (types or {}).items():
                if isinstance(v, dict):
                    photo.setdefault(str(tool), {}).setdefault(typ, _from_v1(v))
    d['v'] = 2
    return d


def _save(db, d):
    db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat, info=excluded.info',
         [ROW, time.time(), json.dumps(d, ensure_ascii=False)])


def _slot(d, mode, tool, typ):
    return d['modes'].setdefault(_mode(mode), {}).setdefault(str(tool), {}).setdefault(_t(typ, 12) or '其他', _new())


def _push(lst, x):
    if x and x not in lst:
        lst.insert(0, x); del lst[KEEP:]


def _hit(s, job, seg, high, desc, now):
    """记一处问题；同一任务 + 同一段已经记过就不再计数（严重程度取高的）。返回是否新记。"""
    for h in s['hits']:
        if h[0] == job and h[1] == seg:
            h[3] = max(h[3], int(high)); return False
    s['clear'] = [c for c in s['clear'] if c[0] != job]   # 这部片之前记过「没再出现」（例如重做后又出现了）：撤掉
    s['hits'].append([job, seg, now, int(high)]); del s['hits'][:-MAX_HITS]
    s['at'] = now; _push(s['eg'], _t(desc, 80))
    return True


def _seg(x, base=1):
    try:
        return int(x.get('seg')) - base
    except (TypeError, ValueError):
        return None


def _record(d, tool, mode, issues, job, seg_of, now):
    for x in issues:
        k = seg_of(x)
        _hit(_slot(d, mode, tool, x.get('type')), job, -1 if k is None else k, x.get('severity') == 'high', x.get('desc'), now)


def note_review(db, tool, review, job=None, mode='photo', now=None):
    """一次整片 AI 复核：每条问题按（任务、段、类型）记一次；这部片没再出现的类型记一笔「没再出现」。复核出错的不记。"""
    review = review or {}
    issues = [x for x in review.get('issues') or [] if isinstance(x, dict)]
    if db is None or not tool or review.get('error'):
        return
    now = time.time() if now is None else now
    if job is None:
        if not issues:
            return
        job = '_' + uuid.uuid4().hex[:12]   # 老调用没给任务号：每次算一部（不去重、不记「没再出现」）
        anon = True
    else:
        anon = False
    with _lock:
        d = load(db)
        _record(d, tool, mode, issues, job, _seg, now)
        if not anon:
            seen = {_t(x.get('type'), 12) or '其他' for x in issues}
            ok = int(review.get('verdict') in PASS)
            for typ, s in (d['modes'].get(_mode(mode), {}).get(str(tool)) or {}).items():
                if typ in seen or any(h[0] == job for h in s['hits']):
                    continue
                c = next((c for c in s['clear'] if c[0] == job), None)
                if c:
                    c[2] = max(c[2], ok)
                else:
                    s['clear'].append([job, now, ok]); del s['clear'][:-MAX_CLEAR]
        _save(db, d)


def note_scout(db, tool, review, job, seg, mode='photo', now=None):
    """试拍单段的检查：问题都算在那一段（seg 从 0 起，是整片里的真实段号）；单段看不出整片，不记「没再出现」。"""
    review = review or {}
    issues = [x for x in review.get('issues') or [] if isinstance(x, dict)]
    if db is None or not tool or not issues or review.get('error'):
        return
    now = time.time() if now is None else now
    with _lock:
        d = load(db)
        _record(d, tool, mode, issues, job or '_' + uuid.uuid4().hex[:12], lambda x: seg, now)
        _save(db, d)


def note_redo(db, tool, segs, review, job=None, mode='photo', now=None):
    """重做完、复核过以后：用户自己指出的问题计数（同一任务同一段只算一次）；AI 指出的问题如果在那一段消失了，记下当时的改法（待验证）。
    segs：[(段号从 0 起, 这次用的那一版)]；那一版上带着 issues（重做时要改的问题）和 triage（每条的改动）。"""
    if db is None or not tool or (review or {}).get('error'):
        return
    now = time.time() if now is None else now
    job = job or '_' + uuid.uuid4().hex[:12]
    after = {}
    for x in (review or {}).get('issues') or []:
        k = _seg(x)
        if k is not None:
            after.setdefault(k, set()).add(x.get('type'))
    with _lock:
        d = load(db); changed = False
        for i, tk in segs:
            if not isinstance(tk, dict) or tk.get('lesson'):
                continue
            tk['lesson'] = True   # 同一版只算一次
            fixes = [_t(e.get('zh'), 120) for x in tk.get('triage') or [] for e in x.get('edits') or []]
            for x in tk.get('issues') or []:
                if x.get('who') == 'user':
                    changed = _hit(_slot(d, mode, tool, USER), job, i, True, x.get('desc'), now) or changed
                elif x.get('type') and x['type'] not in after.get(i, set()):
                    s = _slot(d, mode, tool, x['type'])
                    for z in fixes[:2]:
                        if z and not any(f['text'] == z for f in s['fix']):
                            s['fix'].insert(0, {'text': z, 'job': job, 'at': now}); del s['fix'][KEEP:]
                    changed = True
        if changed:
            _save(db, d)


def _films(s):
    return len({h[0] for h in s['hits']}) + (1 if (s.get('legacy') or {}).get('n') else 0)


def _last(s):
    lg = s.get('legacy') or {}
    return max([h[2] for h in s['hits']] + ([lg.get('at') or 0] if lg.get('n') else []) + [0])


def _score(s, now):
    lg = s.get('legacy') or {}
    v = sum((3 if h[3] else 1) * decay(now - h[2]) for h in s['hits'])
    if lg.get('n'):
        v += (3 if lg.get('high') else 1) * decay(now - (lg.get('at') or 0))
    return v - sum(CLEAN_W * decay(now - c[1]) for c in s['clear'] if c[2])


def _proven(s, f):
    """改法之后、这一类最后一次出现之后，有 ≥ PROVE 部别的片复核过且没再出现。"""
    since = max(f.get('at') or 0, _last(s))
    return len({c[0] for c in s['clear'] if c[1] > since and c[0] != f.get('job')}) >= PROVE


def _used(s, now):
    return not s.get('off') and _films(s) >= MIN_SHOW and _score(s, now) >= MIN_SCORE


def hints(db, tool, mode='photo', now=None):
    """写给导演 AI 的一段提醒（英文，只有类别 + 通用规则）。没有够格的经验、或这个模式不读经验库，返回 ''。"""
    if _mode(mode) not in READ_MODES:
        return ''
    now = time.time() if now is None else now
    types = load(db)['modes'].get(_mode(mode), {}).get(str(tool)) or {}
    rows = sorted(((k, s) for k, s in types.items() if _used(s, now)), key=lambda kv: (_score(kv[1], now), kv[1].get('at') or 0), reverse=True)[:TOP]
    if not rows:
        return ''
    out = ["LESSONS FROM THIS FAMILY'S PAST FILMS ON THIS MODEL (recurring problems in reviews of earlier results; avoid them up front, without adding new content):"]
    for k, s in rows:
        out.append(f'- {k}: {rule(k)}' + (' (Rewrites following this rule have fixed it before.)' if any(_proven(s, f) for f in s['fix']) else ''))
    return '\n'.join(out)


def view(db, now=None):
    """专业版看的清单：按模式、模型、分数排好。n = 出现过的片数，hits = 出现的处数（去重后）。"""
    now = time.time() if now is None else now
    out = []
    for mode, tools in load(db)['modes'].items():
        for tool, types in tools.items():
            for k, s in sorted(types.items(), key=lambda kv: _score(kv[1], now), reverse=True):
                lg = s.get('legacy') or {}
                out.append(dict(mode=mode, tool=tool, type=k, n=_films(s), hits=len(s['hits']), high=sum(h[3] for h in s['hits']) + (1 if lg.get('high') else 0),
                                score=round(_score(s, now), 2), clean=sum(1 for c in s['clear'] if c[2]), eg=s['eg'], rule=rule(k),
                                fix=[dict(text=f['text'], proven=_proven(s, f)) for f in s['fix']], off=bool(s.get('off')),
                                used=_used(s, now), at=s.get('at') or 0, old_n=lg.get('n') or 0))
    return out


def toggle(db, tool, typ, off, mode='photo'):
    with _lock:
        d = load(db); t = d['modes'].get(_mode(mode), {}).get(str(tool)) or {}
        if typ not in t:
            raise LookupError('没有这条经验')
        t[typ]['off'] = bool(off); _save(db, d)
    return view(db)

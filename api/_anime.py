"""动画故事：一句故事 → AI 从素材库挑角色和衣服、写分镜 → 画分镜图 → 每张图变成一个镜头 → 拼成片。
Vercel 和本机共用：这里只核对、报价、改任务记录、排队；写故事、画图、生成都由 Mac 做（见 ../animator.py）。

和照片视频共用 MyVideoJob（params.mode='anime'），状态：
plan_queued → planning → planned（看分镜）→ draw_queued → drawing → drawn（看分镜图）→ queued → … → done（之后的单镜重做、变清晰沿用原来的）

素材库约定（按名字认，不写死是谁）：根文件夹「卡通人物」；图片叫「角色_画风_说明」，例如「小明_C_正面」「小明_C_校服」（「小明 C 手绘 正面」也认）。
有「角色_画风_正面」的就是一个角色；「…合照_画风」用来定身高比例；文字素材「角色说明」是每个人的固定特征。
"""
import json, re, time, uuid
from _core import TOOLS, MUSIC_USD, RATIO_VAL, per_second_usd, review_usd
from _redo import take_dur

ROOT_NAME, NOTES_NAME = '卡通人物', '角色说明'
STYLES = {'C': '手绘', 'A': '精致 3D'}
SHEETS = r'(\d*(转面图|表情图|脸部特写|动作图|细节图|耳朵尾巴情绪|和家人互动|细节与道具)|正面|侧面|透明底|.*总览)'
MAX_SHOTS, SEC = 15, (4, 10)
MAX_VERSIONS = 6
IMG_USD, CHECK_USD, WRITE_USD, DIRECT_USD = 0.075, 0.012, 0.6, 0.45   # 一张分镜图、检查一张、写故事、写 13 镜的英文动作提示词
BUSY = ('plan_queued', 'planning', 'draw_queued', 'drawing', 'queued', 'claimed', 'running', 'redo_queued', 'redoing')


# ---------------- 从素材库认角色 ----------------
def roster(lib, style, thumbs=False):
    """{chars: {名字: {front, side, turn, face, outfits: {衣服: 素材编号}}}, lineup, notes}。素材库里没有角色就报错。"""
    if style not in STYLES:
        raise ValueError('画风只能选手绘或精致 3D')
    from _library import folders, _tree
    fs = folders(lib); root = next((f['id'] for f in fs if f['name'] == ROOT_NAME and not f['parent']), None)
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
    best = max(lineup, key=lambda r: (sum(1 for _ in re.findall('五|全家', r['name'])), float(r['created'])), default=None)   # 人最全的那张
    return dict(chars=chars, lineup=best['id'] if best else None, notes=notes[:4000])


def cast_view(lib, style):
    """给页面看的角色表。"""
    r = roster(lib, style, thumbs=True)
    return dict(style=style, chars=[dict(name=k, thumb=v.get('thumb'), outfits=sorted(v['outfits'])) for k, v in r['chars'].items()])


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
    dur = max(8, min(60, int(req.get('duration') or 30)))
    ratio = req.get('ratio') if req.get('ratio') in ('16:9', '9:16') else '16:9'
    params = dict(mode='anime', style_key=style, duration=dur, ratio=ratio, who=want, roster=ros, n_images=0, sound='music', audio=False, resolution='720p', count=1, tools=[])
    return _insert(db, 'plan_queued', story, params)


def _insert(db, status, story, params):
    jid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]; now = time.time()
    db.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks, request_url) VALUES (?,?,?,?,?,?,?,?)',
         [jid, now, now, status, story, json.dumps(params, ensure_ascii=False), '[]', None])
    return dict(id=jid, created=now, updated=now, status=status, prompt=story, params=params, tasks=[], error=None)


# ---------------- 分镜核对 ----------------
_t = lambda v, n: re.sub(r'\s+', ' ', str(v or '')).strip()[:n]


def clean(sb, ros):
    """AI 写的、页面改过的分镜都过这里：角色、衣服、场景必须真的存在；镜头数和秒数在范围内。"""
    chars = ros['chars']; out = dict(title=_t(sb.get('title'), 40), style=_t(sb.get('style'), 300), props=_t(sb.get('props'), 600),
                                     music=_t(sb.get('music'), 300), music_zh=_t(sb.get('music_zh'), 200), photos=[])
    locs = {}
    for x in (sb.get('locs') or [])[:4]:
        k = _t(x.get('id'), 8)
        if k and _t(x.get('desc'), 10):
            locs[k] = dict(id=k, name=_t(x.get('name'), 30) or k, desc=_t(x.get('desc'), 600))
    if not locs:
        raise ValueError('分镜里没有写场景')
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
        shots.append(dict(sec=max(SEC[0], min(SEC[1], int(round(float(x.get('sec') or 5))))), loc=loc, who=who, frame=frame or action, action=action or frame,
                          cam=_t(x.get('cam'), 120), line=_t(x.get('line'), 40)))
    if not shots:
        raise ValueError('分镜里没有镜头')
    if len(shots) > MAX_SHOTS:
        raise ValueError(f'最多 {MAX_SHOTS} 个镜头，现在有 {len(shots)} 个')
    used = [w for w in chars if any(w in s['who'] for s in shots)]
    given = {c.get('name'): c for c in sb.get('cast') or [] if isinstance(c, dict)}
    out['cast'] = [dict(name=w, outfit=given.get(w, {}).get('outfit') if given.get(w, {}).get('outfit') in chars[w]['outfits'] else '') for w in used]   # '' = 定稿的平常衣服
    out['locs'] = [v for k, v in locs.items() if any(s['loc'] == k for s in shots)]; out['shots'] = shots
    return out


def draw_usd(n_shots, n_locs=0):
    return round((n_shots + n_locs) * (IMG_USD + CHECK_USD), 2)


def chosen(f):
    """这一镜现在用哪张图；没有就 None。"""
    vs = (f or {}).get('v') or []; k = (f or {}).get('pick', 0)
    return vs[k] if 0 <= k < len(vs) else None


# ---------------- 报价和建任务 ----------------
def video_plan(params, req):
    tool = req.get('tool')
    if tool not in TOOLS:
        raise ValueError('先选视频模型')
    cap = TOOLS[tool]; res = req.get('resolution') or '720p'
    if cap['res'] is None:
        res = '模型默认'
    elif res not in cap['res']:
        res = cap['res'][0]
    secs = [take_dur(tool, s['sec']) for s in params['storyboard']['shots']]; total = sum(secs)
    sound = 'silent' if req.get('sound') == 'silent' else 'music'
    video = per_second_usd(tool, res if cap['res'] else '1080p', False) * total
    music = MUSIC_USD if sound == 'music' else 0
    usd = round(video + DIRECT_USD + music + review_usd(total), 2)
    return dict(tool=tool, name=cap['name'], resolution=res, secs=secs, duration=total, sound=sound, video_usd=round(video, 2), usd=usd)


def _tasks(params, q, subs):
    shots = params['storyboard']['shots']
    segs = [dict(i=i, first=i, last=None, duration=d, key=f'{i}-None', status='queued', beat=s['action'] + (f'（{s["line"]}）' if s['line'] else ''))
            for i, (s, d) in enumerate(zip(shots, q['secs']))]
    return [dict(tool=q['tool'], name=q['name'], n=1, resolution=q['resolution'], duration=q['duration'], ratio=params['ratio'], ratio_req=params['ratio'], audio=False,
                 scope=False, anime=True, subs=[s['line'] for s in shots] if subs else [], notes=[], usd_est=q['video_usd'], status='queued',
                 style=params['storyboard'].get('style'), segs=segs)]


# ---------------- 操作 ----------------
def _expect(req, usd):
    if req.get('expect') is not None and abs(float(req['expect']) - usd) > 0.011:
        raise ValueError(f'价格有变化（现在是 ${usd}），没有提交，请再确认一次')


def act(db, req, max_usd):
    """op：replan 重写分镜 / draw 开始画分镜图 / redraw 重画几镜或场景 / pick 换用某个版本 / quote 视频报价 / make 生成视频 / reopen 回到画面（失败的原地回去；做好的复制一份，原片不动）。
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
        _expect(req, draw_usd(len(sb['shots']), len(sb['locs'])))
        p['frames'] = [dict(v=[], pick=0, status='todo') for _ in sb['shots']]; p['plates'] = {x['id']: dict(v=[], pick=0, status='todo') for x in sb['locs']}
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
            else:
                i = x.get('i')
                if type(i) is not int or not 0 <= i < len(sb['shots']):
                    raise LookupError('找不到这一镜')
                f = p['frames'][i]; what = f'第 {i + 1} 镜'; old = {k: sb['shots'][i][k] for k in ('frame', 'who')}
                if isinstance(x.get('shot'), dict):   # 画面、动作、台词、出场的人都可以在这里改
                    test = dict(sb, shots=[dict(s, **({k: x['shot'][k] for k in ('frame', 'action', 'line', 'who', 'sec', 'cam') if k in x['shot']} if n == i else {})) for n, s in enumerate(sb['shots'])])
                    sb = p['storyboard'] = clean(test, p['roster'])
            if not f:
                raise LookupError('找不到这个场景')
            if not x.get('loc'):   # 只写了意见、画面内容没变：在上一版上改，别处不动；内容变了就重新画
                f['touch'] = bool(_t(x.get('note'), 400)) and all(sb['shots'][i][k] == v for k, v in old.items())
            if len(f['v']) >= MAX_VERSIONS:
                raise ValueError(f'{what}已经有 {MAX_VERSIONS} 版，到上限了')
            f.update(status='todo', note=_t(x.get('note'), 400), error=None); cost += 1
        _expect(req, draw_usd(cost)); new = 'draw_queued'
    elif op == 'edit':   # 只改动作、台词、秒数，不用重画
        if st != 'drawn':
            raise ValueError('分镜图还没画好')
        i, sh = req.get('i'), req.get('shot') or {}
        if type(i) is not int or not 0 <= i < len(p['storyboard']['shots']):
            raise LookupError('找不到这一镜')
        s = p['storyboard']['shots'][i]
        p['storyboard'] = clean(dict(p['storyboard'], shots=[dict(x, **({k: sh[k] for k in ('action', 'line', 'sec') if k in sh} if n == i else {})) for n, x in enumerate(p['storyboard']['shots'])]), p['roster'])
        new = 'drawn'
    elif op == 'pick':
        f = p['plates'].get(req['loc']) if req.get('loc') else (p.get('frames') or [])[int(req.get('i'))]
        if st != 'drawn' or not f or type(req.get('k')) is not int or not 0 <= req['k'] < len(f['v']):
            raise LookupError('找不到这个版本')
        f['pick'] = req['k']; new = 'drawn'
    elif op == 'reopen':
        if st not in ('failed', 'done') or not p.get('frames'):
            raise ValueError('这个动画还不能回到画面')
        if st == 'done':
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
        q = video_plan(p, req)
        if q['usd'] > max_usd:
            raise ValueError(f'预估 ${q["usd"]} 超过单次上限 ${max_usd}')
        if op == 'quote':
            return q
        _expect(req, q['usd'])
        subs = req.get('subs', True) is not False
        p.update(tools=[q['tool']], resolution=q['resolution'], sound=q['sound'], audio=False, duration=q['duration'], n_images=len(q['secs']), subs=subs,
                 est_usd=q['usd'], music=p['storyboard'].get('music') or None)
        tasks = _tasks(p, q, subs); new = 'queued'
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

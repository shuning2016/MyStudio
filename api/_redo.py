"""成片之后的修改：单段重做 + 多版本挑选、按复核问题重写提示词、变清晰（放大 / 用草稿正式出片）。
Vercel 和本机共用：这里只报价、改任务记录、排队（status=redo_queued）；真正生成、拼接由 Mac 的 segredo.py 做。

每段的版本存在 seg['takes']：版本 1 是原片，之后每次重做加一个；seg['pick'] 是成片里用的那个。
按问题改：t['fix'] 里先由 AI 写好新提示词（status=ready）给用户看、可改，确认后才重做视频。
变清晰：t['hd'] 里每项是一条高清成片，原来的成片不动。
"""
import json, re, time, uuid
import _qc
from _core import TOOLS, locks_end, per_second_usd, review_usd, MUSIC_USD, ENHANCE_USD_MIN

REDO_PROMPT_USD = 0.28   # Opus 5.5 按问题改一段提示词（看抽帧、判断原因、出补丁，含可能的一次返工）
MAX_TAKES = 6
PROMPT_MAX = {'kling': 2500, 'veo': 4800, 'seedance': 7500, 'muse': 7500, 'museapp': 7500}   # 用户改提示词时的字符上限（要大于 skillbook.BUDGET + REVISE_SLACK）
DRAFT_DAYS = 14          # Seedance 草稿编号的有效期
BUSY = ('queued', 'submitting', 'running')
MODES = {   # 2026-12-18 调研结论：有家人用可灵；没有真人用 Veo / Seedance；只改几秒只有 Seedance 能做
    'kling': dict(name='可灵 V4', tool='kling', edit=False, tip='有家人出镜时用：人物最稳定'),
    'veo': dict(name='Veo 3.1', tool='veo', edit=False, tip='风景、空镜、插画；每段只能 4 / 6 / 8 秒'),
    'seedance': dict(name='Seedance 2.5', tool='seedance', edit=False, tip='没有真人的画面；有清晰真人脸会被拒（不扣费）'),
    'muse': dict(name='Muse Video 2', tool='muse', edit=False, tip='最便宜，适合多试几版；只有 720p，锁不住这一段的结尾画面'),
    'museapp': dict(name='Muse 我的账号', tool='museapp', edit=False, tip='用自己 Muse 账号的额度，不花钱；要等 Muse 定时来取，比较慢；只有 720p'),
    'seedance_edit': dict(name='Seedance 2.5 只改几秒（试验）', tool='seedance', edit=True,
                          tip='只改这一段里指定的几秒，其余画面保留；没有真人才能用；原片秒数也计费'),
}


def picked(s):
    ts = s.get('takes') or []
    k = s.get('pick', 0)
    return ts[k] if isinstance(k, int) and 0 <= k < len(ts) else None


def seg_len(s):
    return float((picked(s) or {}).get('dur') or s['duration'])


def prompt_of(s):
    """成片里这一段实际用的提示词。"""
    return (picked(s) or {}).get('prompt') or s.get('prompt_en') or ''


def draft_of(s):
    """成片里这一段对应的 Seedance 草稿 {id, at}；不是草稿返回 None。版本 1 的任务编号记在分段本身上。"""
    p = picked(s); x = p if p and p['k'] else s
    return dict(id=x['task_id'], at=x.get('submitted_at') or 0) if x.get('draft') and x.get('task_id') else None


def take_dur(tool, want):
    lo, hi = TOOLS[tool]['dur']
    if tool == 'veo':
        return min((4, 6, 8), key=lambda x: (abs(x - want), -x))
    return max(lo, min(hi, int(round(want))))


def ensure_takes(t):
    """第一次重做前，把原片登记成版本 1。"""
    for s in t.get('segs') or []:
        if not s.get('takes'):
            s['takes'] = [dict(k=0, label='原片', tool=t['tool'], status='done', local=s.get('local'), usd=s.get('usd_actual'))]
            s['pick'] = 0


def _find(job, n, seg):
    try:
        n, i = int(n), int(seg)
        if n < 0 or i < 0:
            raise IndexError
        t = job['tasks'][n]; s = t['segs'][i]
    except (IndexError, KeyError, TypeError, ValueError):
        raise LookupError('找不到这一段')
    if t.get('status') != 'done':
        raise ValueError('这条视频还没生成好，不能重做其中一段')
    return t, i, s


def _segs(job, req):
    """请求里的一段（seg）或几段（segs）→ (任务, [(下标, 段)])，按先后排好。"""
    want = req['segs'] if isinstance(req.get('segs'), list) else [req.get('seg')]
    if not want:
        raise ValueError('先选要重做的段')
    got = {}
    for x in want:
        t, i, s = _find(job, req.get('n'), x); got[i] = s
    return t, sorted(got.items())


def _res(tool, t):
    """重做用原片的清晰度；这个工具没有这一档就用它最接近的。"""
    have = TOOLS[tool]['res']
    if not have or t.get('resolution') not in ('480p', '720p', '1080p', '4k'):
        return '1080p'
    return t['resolution'] if t['resolution'] in have else have[0]


def quote(job, req, max_usd, prompts=True):
    """报价，不写任何东西。prompts=False：提示词已经写好，不再算这笔钱。"""
    t, segs = _segs(job, req)
    m = MODES.get(req.get('mode'))
    if not m:
        raise ValueError('不支持的做法')
    if m['edit'] and len(segs) > 1:
        raise ValueError('只改几秒一次只能改一段')
    tool = m['tool']; res = _res(tool, t)
    video = 0; notes = []; extra = {}; durs = {}
    for i, s in segs:
        want = seg_len(s)
        if m['edit']:
            dur = want
            if not 4 <= dur <= 30:
                raise ValueError('这一段不到 4 秒，Seedance 不能只改其中几秒，请用重新生成')
            try:
                a, b = float(req.get('start')), float(req.get('end'))
            except (TypeError, ValueError):
                raise ValueError('写清楚要改这一段的第几秒到第几秒')
            if not (0 <= a < b <= dur + 0.05):
                raise ValueError(f'要改的时间要在这一段的 0–{dur:.1f} 秒之内')
            video += per_second_usd('seedance', res, False) * dur * 2
            notes.append('原片的秒数也计费，所以比重新生成贵')
            extra = dict(start=round(a, 1), end=round(b, 1))
        else:
            dur = take_dur(tool, want)
            if abs(dur - want) > 0.6:
                notes.append(f'第 {i + 1} 段原来 {want:.0f} 秒，{TOOLS[tool]["name"]} 做 {dur} 秒，成片总长会跟着变')
            video += per_second_usd(tool, res, False) * dur
        durs[i] = dur
    if TOOLS[tool].get('account'):   # 不花钱，但用的是每周有限的额度：写明要用几次
        notes.insert(0, f'要用你 Muse 账号的额度：重新生成 {len(segs)} 段、共 {sum(durs.values())} 秒')
    if tool == 'veo' and t['tool'] != 'veo':
        notes.append('Veo 只有横竖两种比例，和原片比例不同时会补边')
    if not locks_end(tool) and any(i + 1 < len(t['segs']) or s.get('last') is not None for i, s in segs):
        notes.append(f'{TOOLS[tool]["name"]} 不能指定结尾画面，和后一段的接缝可能会跳一下')
    if tool in ('muse', 'museapp') and t.get('resolution') in ('1080p', '4k'):
        notes.append('Muse 只有 720p，会比原片糊' + ('；重做第 1 段时，整条成片都会变成 720p' if segs[0][0] == 0 else ''))
    total = sum(durs.get(i, seg_len(x)) for i, x in enumerate(t['segs']))
    music = MUSIC_USD if t.get('music') == 'ok' and not t.get('music_file') else 0
    prompt = 0 if m['edit'] or not prompts else REDO_PROMPT_USD * len(segs)
    usd = round(video + prompt + review_usd(total) + music, 2)
    if usd > max_usd:
        raise ValueError(f'预估 ${usd} 超过单次上限 ${max_usd}')
    return dict(mode=req['mode'], tool=tool, name=m['name'], tip=m['tip'], dur=round(sum(durs.values()), 1), durs=durs, muse=len(segs) if TOOLS[tool].get('account') else 0, res=res, usd=usd, video_usd=round(video, 2),
                prompt_usd=round(prompt, 2), write_usd=round(REDO_PROMPT_USD * len(segs), 2), review_usd=review_usd(total), notes=notes, **extra)


def _notes(t, segs, req):
    """勾选的问题（AI 看出的用下标，用户自己加的用编号）+ 补充要求 → (每段的修改说明文字, 每段的问题清单)。内容以任务里存的为准，页面只传编号。"""
    iss = (t.get('review') or {}).get('issues') or []; mine = {x['id']: x for x in t.get('my_issues') or []}
    own = str(req.get('note') or '').strip()[:600]
    by = {i: [] for i, _ in segs}; full = {i: [] for i, _ in segs}
    for k in req.get('issues') or []:
        if isinstance(k, str) and k in mine:
            x = mine[k]; i = x['seg']
            line = f'用户指出，{"本段第 %.1f 秒" % x["at"] if x.get("at") is not None else "整段"}：{x["desc"]}'
            one = dict(who='user', at=x.get('at'), desc=x['desc'])
        elif isinstance(k, int) and not isinstance(k, bool) and 0 <= k < len(iss):
            x = iss[k]; i = int(x['seg']) - 1
            at = max(0, float(x['t']) - sum(seg_len(s) for s in t['segs'][:i]))
            line = f'本段第 {at:.1f} 秒：{x["desc"]} → 改法：{x["fix"]}'
            one = dict(who='ai', at=round(at, 1), desc=x['desc'], fix=x.get('fix') or '', type=x.get('type') or '')
        else:
            raise ValueError('问题列表有变化，请刷新后重新选')
        if i not in by:
            raise ValueError(f'选中的问题在第 {i + 1} 段，但没有选重做这一段')
        by[i].append(line); full[i].append(one)
    out = {}
    for i, lines in by.items():
        lines += [own] if own else []
        full[i] += [dict(who='user', at=None, desc=own)] if own else []
        if not lines:
            raise ValueError(f'第 {i + 1} 段还没写要改什么：勾选一条问题，或者写一句')
        out[i] = '\n'.join(lines)
    return out, full


_N = {c: i for i, c in enumerate('一二三四五六七八九十', 1)}
_N.update({'两': 2, '首': 1})
_WHERE = re.compile(r'第\s*(\d+|[一二两三四五六七八九十])\s*(?:个|幅|张|段|幕|条)?\s*(幕|段|场景|场|镜头|画面|幅|张|照片|图)')
_ALL = re.compile(r'(每|各|所有|全部|几|整)个?(段|幕|场景|镜头|画面)|全片|整条|整个视频|从头到尾|转场|转景|场景之间|段之间')


def route(t, desc, seg, photos=(), at=None):
    """用户写「第三幕佛珠太大」却记在第 1 段，那一段重做时别的段永远收不到（2026-12-18 真发生过）。
    按写的字猜该记到哪：返回 [{desc, segs, why}]，一行一条。猜错没关系，页面会让用户确认。"""
    n = len(t['segs']); out = []
    for line in [x.strip(' ；;') for x in re.split(r'[\n\r]+', str(desc or ''))]:
        if not line:
            continue
        m = _WHERE.search(line); segs, why = [seg], ''
        k = (int(m.group(1)) if m.group(1).isdigit() else _N[m.group(1)]) if m else 0
        if 1 <= k <= n:
            segs = [k - 1]
        elif k == n + 1 and len(photos or []) == n + 1:      # 三张照片只有两段：第三幅画在最后一段的结尾
            segs = [n - 1]
        elif not m and n > 1 and at is None and _ALL.search(line):   # 指明了第几秒的，就是那一段的事
            segs = list(range(n)); why = '说的是整条视频，每一段都记上'
        if segs != [seg] and not why:
            why = f'写的是「{m.group(0)}」'
        out.append(dict(desc=line[:300], segs=segs, why=why))
    return out


def _add_issue(t, i, s, req):
    """用户自己看出的问题：记在任务上，换手机、刷新都还在。at 是这一段里的第几秒，不填就是整段。"""
    desc = str(req.get('desc') or '').strip()[:300]
    if not desc:
        raise ValueError('写一句哪里有问题')
    mine = t.setdefault('my_issues', [])
    if len(mine) >= 20:
        raise ValueError('最多记 20 条，先删掉不要的')
    at = req.get('at')
    if at is not None:
        at = round(float(at), 1)
        if not 0 <= at <= seg_len(s) + .1:
            raise ValueError(f'时间要在这一段的 0–{seg_len(s):.1f} 秒之内')
    mine.append(dict(id='u' + uuid.uuid4().hex[:8], seg=i, at=at, desc=desc))


def _used(t, ids):
    """用户的问题交给了哪个版本去改（只作提示；没改好还能再选）。"""
    for x in t.get('my_issues') or []:
        if x['id'] in (ids or []):
            x['used'] = len(t['segs'][x['seg']]['takes'])


def _expect(req, usd):
    """用户看到的价格和实际不一致就不提交。"""
    if req.get('expect') is not None and abs(float(req['expect']) - usd) > 0.011:
        raise ValueError(f'价格有变化（现在是 ${usd}），没有提交，请再确认一次')


def _add_takes(t, segs, q, notes, prompts=None, issues=None, ratio=None):
    ensure_takes(t)
    for i, s in segs:
        if any(x['status'] in BUSY for x in s['takes']):
            raise PermissionError(f'第 {i + 1} 段已经在重做了')
        if len(s['takes']) >= MAX_TAKES:
            raise ValueError(f'第 {i + 1} 段已经有 {MAX_TAKES} 个版本，到上限了')
    t['last_redo'] = {'edited': prompts is not None,
                      'parts': [{'i': i, 'k': len(s['takes'])} for i, s in segs]}
    for i, s in segs:
        s['takes'].append(dict(k=len(s['takes']), label=q['name'], mode=q['mode'], tool=q['tool'], dur=q['durs'][i], res=q['res'],
                               status='queued', note=notes[i], usd_est=round(q['usd'] / len(segs), 2), created=time.time(),
                               **({'given': prompts[i]} if prompts else {}), **({'issues': issues[i]} if issues else {}), **({'ratio': ratio} if ratio else {}), **{x: q[x] for x in ('start', 'end') if x in q}))


# ---------- 变清晰 ----------
def hd_options(t, max_usd, now=None):
    """这条成片能怎么变清晰、各多少钱；不能用的写明原因。1080p 以上的成片没有可选项。"""
    if t.get('status') != 'done' or t.get('resolution') not in ('480p', '720p'):
        return []
    secs = sum(seg_len(s) for s in t['segs'])
    out = [dict(k='up-pro', kind='up', tier='professional', res='1080p', name='专业放大到 1080p', usd=round(ENHANCE_USD_MIN['pro'] * secs / 60, 2),
                tip='画面和动作不变，细节补得最好；比较慢，20 秒可能要半小时'),
           dict(k='up-std', kind='up', tier='standard', res='1080p', name='标准放大到 1080p', usd=max(.01, round(ENHANCE_USD_MIN['std'] * secs / 60, 2)),
                tip='画面和动作不变，主要是变锐利；最便宜')]
    if t['tool'] == 'seedance' and t['resolution'] == '480p':
        ds = [draft_of(s) for s in t['segs']]; now = now or time.time()
        why = ('成片里有的段不是 Seedance 480p 草稿（比如换了别的模型重做），只能放大' if not all(ds) else
               f'草稿已经超过 {DRAFT_DAYS} 天，失效了，只能放大' if any(now - d['at'] > (DRAFT_DAYS - .1) * 86400 for d in ds) else None)
        for res, name in (('1080p', '正式出 1080p'), ('4k', '正式出 4K')):
            out.append(dict(k='final-' + res, kind='final', tier=None, res=res, name=name, usd=round(per_second_usd('seedance', res, False) * secs, 2), why=why,
                            tip='用同一份草稿重新生成，是真正的高清细节；构图、动作基本一致，但不保证每一帧都一样' + ('，各段接缝可能有轻微跳动' if len(t['segs']) > 1 else '')))
    for x in out:
        if x['usd'] > max_usd and not x.get('why'):
            x['why'] = f'超过单次上限 ${max_usd:g}'
        if any(h['key'] == x['k'] and h['status'] == 'done' and not h.get('stale') for h in t.get('hd') or []):
            x['why'] = '已经做过了，见下面的高清版本'
    return out


def _add_hd(t, req, max_usd):
    o = next((x for x in hd_options(t, max_usd) if x['k'] == req.get('k')), None)
    if not o:
        raise ValueError('这条视频不能这样变清晰')
    if o.get('why'):
        raise ValueError(o['why'])
    _expect(req, o['usd'])
    parts = ([dict(tool='enhance', status='queued')] if o['kind'] == 'up' else
             [dict(tool='seedance', status='queued', draft_id=draft_of(s)['id']) for s in t['segs']])
    hd = t.setdefault('hd', [])
    hd.append(dict(i=len(hd), key=o['k'], kind=o['kind'], tier=o['tier'], res=o['res'], name=o['name'], usd_est=o['usd'], status='queued', created=time.time(), parts=parts))


def _commit(db, jid, job, read_job, status='redo_queued'):
    """status=None：不排队，只改记录，整单状态按质检结论重算（定稿后待处理 → 完成）。"""
    status = status or _qc.job_status(job['tasks'])
    _, n = db.q("UPDATE MyVideoJob SET status=?, tasks=?, updated=? WHERE id=? AND status=?",
                [status, json.dumps(job['tasks'], ensure_ascii=False), time.time(), jid, job['status']])
    if n != 1:
        raise PermissionError('任务刚刚有变化，请刷新后再试')
    return read_job(db, jid)


def scout_answer(db, job, req, read_job):
    """难的一段先拍、AI 看出严重问题、停下来以后，用户的回答（不花新的钱）：
    go=True 按原来确认的价格继续拍剩下的段；go=False 剩下的段不拍了、不扣钱，先拍好的那段留在 Mac 上；
    again=True 先按问题改提示词、只重拍试的那一段（只给自己的 Muse 账号：多用一次额度，所以要用户点）。"""
    if job['status'] != 'held':
        raise PermissionError('这条视频没有在等你决定，请刷新')
    try:
        t = job['tasks'][int(req.get('n') or 0)]
    except (IndexError, TypeError, ValueError):
        raise LookupError('找不到这一条')
    if t.get('status') != 'held':
        raise PermissionError('这一条没有在等你决定，请刷新')
    go = bool(req.get('go')); sc = t.setdefault('scout', {}); again = bool(req.get('again'))
    if again and not _qc.free(t.get('tool')):
        raise ValueError('付费模型不能在这里重拍，请选「先不拍」，改分镜后重新做')
    go = go or again
    for s in t['segs']:
        if s['status'] == 'held':
            s['status'] = 'queued' if go else 'skipped'
    if go:
        t['status'] = 'running'; sc['state'] = 'again' if again else 'go'
    else:
        k = sc.get('seg', 0)
        t.update(status='failed', error=f'你选了先不拍：剩下的段没有提交、没有扣钱。先拍的第 {k + 1} 段已计费，存在 Mac 的 outputs 里。可以改分镜后重新做。')
        sc['state'] = 'stop'
    left = [x for x in job['tasks'] if x.get('status') == 'held']
    new = 'held' if left else 'queued' if any(x.get('status') not in ('done', 'failed', 'unknown', 'error', 'timeout') for x in job['tasks']) else _qc.job_status(job['tasks'])
    _, k = db.q("UPDATE MyVideoJob SET status=?, tasks=?, updated=? WHERE id=? AND status='held'",
                [new, json.dumps(job['tasks'], ensure_ascii=False), time.time(), job['id']])
    if k != 1:
        raise PermissionError('任务刚刚有变化，请刷新后再试')
    return read_job(db, job['id'])


def queue_redo(job, req, max_usd):
    """「按问题重做」：报价、核价、把勾选的问题变成修改说明，给要重做的段各加一个排队的版本（只改记录，不提交）。
    页面上点按钮（request 的 op=redo）和 Mac 上免费工具的自动重做（worker.settle）都走这里。"""
    q = quote(job, req, max_usd); t, segs = _segs(job, req); _expect(req, q['usd'])
    notes, full = _notes(t, segs, req)
    _add_takes(t, segs, q, notes, issues=full); _used(t, req.get('issues')); t.pop('fix', None)
    return q


def request(db, jid, req, max_usd, read_job):
    """不花钱：quote 报价、hd_quote 变清晰的选项和价格、pick 换用某个版本（Mac 重新拼接）、drop_fix 放弃写好的提示词、
    issue_add / issue_del 记下或删掉用户自己看出的问题、
    finalize / reopen 定稿或继续修改、saved 记下已存进素材库。
    要花钱（都先报价，expect 对不上就不提交）：redo 直接重做；prompts 先按问题重写提示词；redo_fix 用写好的提示词重做；hd 变清晰。"""
    job = read_job(db, jid)
    if not job:
        raise LookupError('找不到这个任务')
    op = req.get('op')
    if op == 'scout':
        return scout_answer(db, job, req, read_job)
    if op == 'quote':
        return quote(job, req, max_usd, prompts=not req.get('fix'))
    if op == 'hd_quote':
        return {'options': hd_options(_find(job, req.get('n'), 0)[0], max_usd)}
    if job['status'] in ('redo_queued', 'redoing'):
        raise PermissionError('上一个修改还在处理，等它做完再改')
    if job['status'] not in _qc.FINISHED:
        raise ValueError('视频还没生成好')
    if op in ('redo', 'prompts', 'redo_fix', 'pick') and _find(job, req.get('n'), 0)[0].get('final'):
        raise ValueError('这条已经定稿了；要再改，先点「继续修改」')
    if op == 'pick':
        t, i, s = _find(job, req.get('n'), req.get('seg')); ensure_takes(t)
        try:
            k = int(req.get('take'))
            tk = s['takes'][k]
        except (IndexError, TypeError, ValueError):
            raise LookupError('找不到这个版本')
        if tk['status'] != 'done':
            raise ValueError('这个版本没有生成成功，不能用')
        if k == s.get('pick', 0) and not t.get('redo_error'):
            return job
        s['pick'] = k; t['restitch'] = True
    elif op == 'add_music':   # 出片时连不上 Compass、没配上乐的：现在补（约 $0.08）
        t, _, _ = _find(job, req.get('n'), 0)
        if not t.get('music_missed') or t.get('final'):
            raise ValueError('这条视频不用补配乐')
        ensure_takes(t); t['music_add'] = True; t['restitch'] = True; t.pop('redo_error', None)
    elif op in ('finalize', 'reopen', 'saved'):
        t, _, _ = _find(job, req.get('n'), 0)
        if op == 'finalize':
            if (t.get('fix') or {}).get('status') == 'ready':
                raise ValueError('还有一份写好的新提示词没用：先用它重做，或者点「不要了」')
            t['final'] = time.time()
        elif op == 'reopen':
            t.pop('final', None)
        else:
            hd = req.get('hd')
            if hd is not None and not (isinstance(hd, int) and 0 <= hd < len(t.get('hd') or []) and t['hd'][hd]['status'] == 'done'):
                raise ValueError('找不到这个高清版本')
            t['saved'] = dict(hd=hd, at=time.time())
        return _commit(db, jid, job, read_job, None)
    elif op == 'redo':
        queue_redo(job, req, max_usd)
    elif op == 'prompts':
        q = quote(job, req, max_usd); t, segs = _segs(job, req)
        if MODES[req['mode']]['edit']:
            raise ValueError('“只改几秒”不用写提示词，直接重做就可以')
        _expect(req, q['write_usd']); notes, full = _notes(t, segs, req); ensure_takes(t)
        t['fix'] = dict(status='queued', mode=req['mode'], name=q['name'], created=time.time(), mine=[k for k in req.get('issues') or [] if isinstance(k, str)],
                        items=[dict(seg=i, note=notes[i], issues=full[i], dur=q['durs'][i]) for i, _ in segs])
    elif op == 'redo_fix':
        t, _, _ = _find(job, req.get('n'), 0); fx = t.get('fix') or {}
        if fx.get('status') != 'ready':
            raise ValueError('新提示词还没写好')
        r2 = dict(req, mode=fx['mode'], segs=[x['seg'] for x in fx['items']])
        q = quote(job, r2, max_usd, prompts=False); _, segs = _segs(job, r2); _expect(req, q['usd'])
        edits = req.get('prompts') if isinstance(req.get('prompts'), dict) else {}
        texts = {x['seg']: str(edits.get(str(x['seg']), x['prompt'])).strip() for x in fx['items']}
        for i, v in texts.items():
            if not 20 <= len(v) <= PROMPT_MAX[q['tool']]:
                raise ValueError(f'第 {i + 1} 段的提示词要在 20–{PROMPT_MAX[q["tool"]]} 个字符之间（现在 {len(v)}）')
        _add_takes(t, segs, q, {x['seg']: x['note'] for x in fx['items']}, texts, ratio=fx.get('ratio')); _used(t, fx.get('mine')); t.pop('fix')
    elif op == 'drop_fix':
        t, _, _ = _find(job, req.get('n'), 0); t.pop('fix', None)
        return _commit(db, jid, job, read_job, None)
    elif op == 'issue_route':   # 只看看该记到哪一段，不写任何东西
        t, i, _ = _find(job, req.get('n'), req.get('seg'))
        return {'parts': route(t, req.get('desc'), i, (job['params'].get('storyboard') or {}).get('photos'), req.get('at'))}
    elif op == 'issue_add':
        if isinstance(req.get('parts'), list):   # 确认过的几条，各记到各的段
            if not 1 <= len(req['parts']) <= 10:
                raise ValueError('一次记 1–10 条')
            for x in req['parts']:
                t, i, s = _find(job, req.get('n'), x.get('seg')); _add_issue(t, i, s, x)
        else:
            t, i, s = _find(job, req.get('n'), req.get('seg')); _add_issue(t, i, s, req)
        return _commit(db, jid, job, read_job, None)
    elif op == 'issue_del':
        t, _, _ = _find(job, req.get('n'), 0); t['my_issues'] = [x for x in t.get('my_issues') or [] if x['id'] != req.get('issue')]
        return _commit(db, jid, job, read_job, None)
    elif op == 'hd':
        t, _, _ = _find(job, req.get('n'), 0); _add_hd(t, req, max_usd)
    else:
        raise ValueError('不支持的操作')
    return _commit(db, jid, job, read_job)

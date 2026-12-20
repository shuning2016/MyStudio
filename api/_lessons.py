"""经验库：每次 AI 复核、每次重做后自动记下「哪个模型常出什么问题、哪种改法修好了」，以后写导演提示词时提前避开。
不花钱，用户不用管（简化版看不见）；专业版能看到全部条目，觉得不对的可以停用。

存在 MyVideoWorker 表 id='lessons' 那一行的 info 里（Mac 和手机都能读到，不新建表）。结构：
  {"v": 1, "tools": {工具: {问题类型: {n, high, eg: [最近 3 条问题], fix: [最近 3 条有效改法], off, at}}}}
- n：出现次数（复核和用户指出的都算），high：其中严重的次数
- fix：重做后这类问题在那一段消失了，就把当时的改法（「原来 → 现在」）记下来
- 只有出现 ≥ MIN_SHOW 次、没被停用的类型，才会写进提示词（偶发一次不算规律）
"""
import json, re, threading, time

ROW = 'lessons'
MIN_SHOW = 2      # 至少出现几次才算经验
TOP = 3           # 每个模型最多提醒几条
KEEP = 3          # 例子、改法各留几条
USER = '你指出的'   # 用户自己写的问题没有类型，归到这一类
_lock = threading.Lock()
_t = lambda s, n: re.sub(r'\s+', ' ', str(s or '')).strip()[:n]


def load(db):
    if db is None:
        return {'v': 1, 'tools': {}}
    try:
        rows, _ = db.q('SELECT info FROM MyVideoWorker WHERE id=?', [ROW])
        d = json.loads(rows[0]['info'] or '{}') if rows else {}
    except Exception:
        d = {}
    d.setdefault('v', 1); d.setdefault('tools', {})
    return d


def _save(db, d):
    db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat, info=excluded.info',
         [ROW, time.time(), json.dumps(d, ensure_ascii=False)])


def _slot(d, tool, typ):
    return d['tools'].setdefault(str(tool), {}).setdefault(_t(typ, 12) or '其他', {'n': 0, 'high': 0, 'eg': [], 'fix': [], 'off': False, 'at': 0})


def _push(lst, x):
    if x and x not in lst:
        lst.insert(0, x); del lst[KEEP:]


def note_review(db, tool, review):
    """一次 AI 复核的结果：每条问题按类型计数。复核出错的不记。"""
    issues = [x for x in (review or {}).get('issues') or [] if isinstance(x, dict)]
    if db is None or not tool or not issues or (review or {}).get('error'):
        return
    with _lock:
        d = load(db)
        for x in issues:
            s = _slot(d, tool, x.get('type')); s['n'] += 1; s['high'] += x.get('severity') == 'high'; s['at'] = time.time()
            _push(s['eg'], _t(x.get('desc'), 80))
        _save(db, d)


def note_redo(db, tool, segs, review):
    """重做完、复核过以后：用户自己指出的问题计数；AI 指出的问题如果在那一段消失了，记下当时的改法。
    segs：[(段号从 0 起, 这次用的那一版)]；那一版上带着 issues（重做时要改的问题）和 triage（每条的改动）。"""
    if db is None or not tool or (review or {}).get('error'):
        return
    after = {}
    for x in (review or {}).get('issues') or []:
        try:
            after.setdefault(int(x.get('seg')) - 1, set()).add(x.get('type'))
        except (TypeError, ValueError):
            pass
    with _lock:
        d = load(db); changed = False
        for i, tk in segs:
            if not isinstance(tk, dict) or tk.get('lesson'):
                continue
            tk['lesson'] = True   # 同一版只算一次
            fixes = [_t(e.get('zh'), 120) for x in tk.get('triage') or [] for e in x.get('edits') or []]
            for x in tk.get('issues') or []:
                if x.get('who') == 'user':
                    s = _slot(d, tool, USER); s['n'] += 1; s['high'] += 1; s['at'] = time.time(); _push(s['eg'], _t(x.get('desc'), 80)); changed = True
                elif x.get('type') and x['type'] not in after.get(i, set()):
                    s = _slot(d, tool, x['type'])
                    for z in fixes[:2]:
                        _push(s['fix'], z)
                    changed = True
        if changed:
            _save(db, d)


def hints(db, tool):
    """写给导演 AI 的一段提醒（中文）。没有够格的经验返回 ''。"""
    rows = sorted(((k, v) for k, v in (load(db)['tools'].get(str(tool)) or {}).items() if v['n'] >= MIN_SHOW and not v.get('off')),
                  key=lambda kv: (kv[1]['high'] * 2 + kv[1]['n'], kv[1]['at']), reverse=True)[:TOP]
    if not rows:
        return ''
    out = ['LESSONS FROM THIS FAMILY\'S PAST FILMS ON THIS MODEL (reviews of earlier results; avoid these up front, without adding new content):']
    for k, v in rows:
        line = f'- {k}：出现 {v["n"]} 次' + (f'，例如「{v["eg"][0]}」' if v['eg'] else '')
        if v['fix']:
            line += f'；之前有效的改法：「{v["fix"][0]}」'
        out.append(line)
    return '\n'.join(out)


def view(db):
    """专业版看的清单：按模型、次数排好。"""
    out = []
    for tool, types in load(db)['tools'].items():
        for k, v in sorted(types.items(), key=lambda kv: kv[1]['n'], reverse=True):
            out.append(dict(tool=tool, type=k, n=v['n'], high=v['high'], eg=v['eg'], fix=v['fix'], off=bool(v.get('off')),
                            used=v['n'] >= MIN_SHOW and not v.get('off'), at=v.get('at') or 0))
    return out


def toggle(db, tool, typ, off):
    with _lock:
        d = load(db); t = d['tools'].get(str(tool)) or {}
        if typ not in t:
            raise LookupError('没有这条经验')
        t[typ]['off'] = bool(off); _save(db, d)
    return view(db)

"""素材库（简单版、专业版、手机、本机共用一份）。
- 目录和说明存 Turso 的 MyVideoFolder / MyVideoAsset 两张表；文字类（提示词、skill）的内容也在表里。
- 图片 / 视频 / 音频原文件在 Mac 的 library/ 目录（不进仓库），另有一份在 R2（随机指纹链接）。表里只有一张小缩略图，要家庭口令才读得到。
- 手机要看原文件时，由 Mac 传一份到 R2（lib/ 目录长期保留；原件换了或彻底删除时一起删）。
- 需要 Mac 动手的事写在 todo 列里，由 maclib.py 处理。
"""
import json, os, re, time, uuid

KINDS = ('prompt', 'skill', 'image', 'video', 'audio', 'other')
TEXT_KINDS = ('prompt', 'skill')
TRASH_DAYS = 30
OPEN_TTL_S = 3650 * 86400     # R2 里的素材长期保留（以前 Vercel Blob 1 天过期）
PART_MAX = 4 * 1024 * 1024    # Vercel 单次请求上限约 4.5MB，大文件分块传
MAX_PARTS = 100               # 单个文件最大约 400MB
TEXT_MAX = 200_000
PAGE = 60
EXT_KIND = {**dict.fromkeys(('jpg', 'jpeg', 'png', 'webp', 'gif', 'heic'), 'image'), **dict.fromkeys(('mp4', 'mov', 'm4v', 'webm'), 'video'),
            **dict.fromkeys(('mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'), 'audio')}
SCHEMA = [
    "CREATE TABLE IF NOT EXISTS MyVideoFolder (id TEXT PRIMARY KEY, parent TEXT, name TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS MyVideoAsset (id TEXT PRIMARY KEY, folder TEXT, kind TEXT NOT NULL, name TEXT NOT NULL, note TEXT, text TEXT, "
    "ext TEXT, size INTEGER, w INTEGER, h INTEGER, dur REAL, thumb TEXT, status TEXT NOT NULL, error TEXT, todo TEXT, url TEXT, url_exp REAL, "
    "source TEXT, created REAL NOT NULL, updated REAL NOT NULL, deleted REAL)",
]
LIST_COLS = ('id, folder, kind, name, note, substr(text, 1, 160) AS snippet, length(text) AS chars, ext, size, w, h, dur, thumb, status, error, '
             'todo IS NOT NULL AS busy, source, created, updated, deleted')


def ensure_schema(db):
    for s in SCHEMA:
        db.q(s, [])


def _name(v, what='名字'):
    v = re.sub(r'[\x00-\x1f]', ' ', str(v or '')).strip()
    if not v:
        raise ValueError(f'{what}不能为空')
    if len(v) > 80:
        raise ValueError(f'{what}最多 80 个字')
    return v


def _num(x, k, f=float):
    if x.get(k) is not None:
        x[k] = f(float(x[k]))


def _asset(r):
    r = dict(r)
    for k in ('size', 'w', 'h', 'chars'):
        _num(r, k, int)
    for k in ('dur', 'created', 'updated', 'deleted', 'url_exp'):
        _num(r, k)
    if 'busy' in r:
        r['busy'] = bool(int(r['busy'] or 0))
    return r


# ---------------- 固定分区 ----------------
# 每个人的素材库最外层固定有这几个文件夹（做视频、动画时从这里挑角色和场景；做好的成品存这里）。
# 分区本身不能改名、移动、删除（程序靠名字找它们），里面的子文件夹和文件随便增删改。
SECTIONS = (('角色', ''), ('场景', ''), ('成品', ''), ('照片视频', '成品'), ('动画', '成品'))
LEGACY = {'角色': '卡通人物'}   # 2026-12-20 以前角色放在「卡通人物」，第一次打开时改名过来


def _sys_path(fs, f):
    """系统分区返回 '角色' / '成品/动画' 这样的路径，普通文件夹返回 None。"""
    by = {x['id']: x for x in fs}
    path = [f['name']]; p = f.get('parent')
    while p:
        if p not in by:
            return None
        path.insert(0, by[p]['name']); p = by[p].get('parent')
    s = '/'.join(path)
    return s if any(s == (f'{par}/{n}' if par else n) for n, par in SECTIONS) else None


def ensure_sections(db, fs=None):
    """缺哪个分区就补哪个；旧的「卡通人物」改名成「角色」。返回最新的文件夹列表。"""
    fs = fs if fs is not None else _folders(db)
    top = lambda n, par=None: next((f for f in fs if f['name'] == n and (f.get('parent') or None) == par), None)
    for name, par in SECTIONS:
        pid = top(par)['id'] if par else None
        if top(name, pid):
            continue
        old = not par and LEGACY.get(name) and top(LEGACY[name])
        if old:
            db.q('UPDATE MyVideoFolder SET name=?, updated=? WHERE id=?', [name, time.time(), old['id']])
        else:
            db.q('INSERT INTO MyVideoFolder (id, parent, name, created, updated) VALUES (?,?,?,?,?)', [uuid.uuid4().hex[:12], pid, name, time.time(), time.time()])
        fs = _folders(db)
    return fs


def section(db, path, fs=None):
    """'场景'、'成品/动画' → 文件夹编号（没有就先建）。"""
    fs = ensure_sections(db, fs)
    want = path.split('/'); pid = None
    for n in want:
        pid = next(f['id'] for f in fs if f['name'] == n and (f.get('parent') or None) == pid)
    return pid


# ---------------- 文件夹 ----------------
def _folders(db):
    rows, _ = db.q('SELECT id, parent, name, created, updated FROM MyVideoFolder ORDER BY name', [])
    return rows


def folders(db, fs=None):
    """带 sys 字段：系统分区是 '角色' / '成品/动画' 这样的路径，普通文件夹没有这个字段。"""
    fs = [dict(f) for f in (fs if fs is not None else _folders(db))]
    for f in fs:
        s = _sys_path(fs, f)
        if s:
            f['sys'] = s
    return fs


def _folder(db, fid):
    """'' / None = 最外层；否则必须存在。"""
    if not fid:
        return None
    rows, _ = db.q('SELECT id FROM MyVideoFolder WHERE id=?', [str(fid)])
    if not rows:
        raise LookupError('找不到这个文件夹，可能已被删除')
    return str(fid)


def _tree(fs, fid):
    """fid 和它下面所有层级的文件夹。"""
    out, todo = [], [fid]
    while todo:
        x = todo.pop()
        if x not in out:
            out.append(x); todo += [f['id'] for f in fs if f['parent'] == x]
    return out


def _no_dup(fs, parent, name, skip=None):
    if any(f['parent'] == parent and f['name'] == name and f['id'] != skip for f in fs):
        raise ValueError(f'这里已经有叫「{name}」的文件夹')


def add_folder(db, name, parent=None):
    name, parent = _name(name, '文件夹名'), _folder(db, parent)
    _no_dup(folders(db), parent, name)
    fid, now = uuid.uuid4().hex[:12], time.time()
    db.q('INSERT INTO MyVideoFolder (id, parent, name, created, updated) VALUES (?,?,?,?,?)', [fid, parent, name, now, now])
    return {'id': fid, 'parent': parent, 'name': name}


def edit_folder(db, fid, name=None, parent='='):
    """parent='=' 表示不移动。"""
    if not _folder(db, fid):
        raise ValueError('最外层不能修改')
    fs = folders(db); cur = next(f for f in fs if f['id'] == fid)
    if cur.get('sys') and ((name is not None and _name(name, '文件夹名') != cur['name']) or (parent != '=' and (_folder(db, parent) or None) != (cur['parent'] or None))):
        raise ValueError(f'「{cur["sys"]}」是固定分区，不能改名或移动；里面的文件夹和文件可以随便改')
    name = cur['name'] if name is None else _name(name, '文件夹名')
    if parent == '=':
        parent = cur['parent']
    else:
        parent = _folder(db, parent)
        if parent in _tree(fs, fid):
            raise ValueError('不能把文件夹移到它自己里面')
    _no_dup(fs, parent, name, fid)
    db.q('UPDATE MyVideoFolder SET name=?, parent=?, updated=? WHERE id=?', [name, parent, time.time(), fid])
    return {'id': fid, 'parent': parent, 'name': name}


def delete_folder(db, fid):
    """连同子文件夹一起删；里面的文件进回收站（30 天内可恢复）。先移文件再删文件夹，中途断了也不会丢文件。"""
    if not _folder(db, fid):
        raise ValueError('最外层不能删除')
    fs = folders(db)
    if any(f.get('sys') for f in fs if f['id'] in _tree(fs, fid)):
        raise ValueError('固定分区（角色、场景、成品）不能删除；可以删里面的文件夹和文件')
    ids = _tree(fs, fid); n = 0; now = time.time()
    for x in ids:
        n += db.q('UPDATE MyVideoAsset SET deleted=?, updated=? WHERE folder=? AND deleted IS NULL', [now, now, x])[1]
    for x in reversed(ids):
        db.q('DELETE FROM MyVideoFolder WHERE id=?', [x])
    return {'folders': len(ids), 'files': n}


# ---------------- 文件 ----------------
def list_assets(db, folder=None, q='', kind='', trash=False, offset=0):
    """q 有内容时搜全部文件夹（名字、备注、文字内容）。"""
    where, args = ['deleted IS NOT NULL' if trash else 'deleted IS NULL'], []
    q = (q or '').strip()[:80]
    if q:
        like = '%' + re.sub(r'([%_\\])', r'\\\1', q) + '%'
        where.append("(name LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\' OR text LIKE ? ESCAPE '\\')"); args += [like] * 3
    elif not trash and folder != '*':
        if folder:
            where.append('folder=?'); args.append(str(folder))
        else:
            where.append('folder IS NULL')
    ks = [k for k in (kind or '').split(',') if k in KINDS]
    if ks:
        where.append('kind IN (' + ','.join('?' * len(ks)) + ')'); args += ks
    rows, _ = db.q(f'SELECT {LIST_COLS} FROM MyVideoAsset WHERE {" AND ".join(where)} ORDER BY created DESC, id LIMIT {PAGE + 1} OFFSET ?',
                   args + [max(0, int(offset or 0))])
    return {'assets': [_asset(r) for r in rows[:PAGE]], 'more': len(rows) > PAGE}


def get_asset(db, aid, alive=True):
    rows, _ = db.q('SELECT * FROM MyVideoAsset WHERE id=?', [str(aid or '')])
    if not rows or (alive and rows[0].get('deleted') is not None):
        raise LookupError('找不到这个素材，可能已被删除')
    return _asset(rows[0])


def public(a):
    """给页面看的字段：过期的临时链接不给。"""
    a = dict(a); a['busy'] = bool(a.pop('todo', None)); exp = a.pop('url_exp', None)
    if not (a.get('url') and exp and exp > time.time()):
        a['url'] = None
    return a


def _insert(db, kind, name, folder, status, text=None, note=None, ext=None, todo=None, source=None, thumb=None, size=None):
    aid, now = uuid.uuid4().hex[:16], time.time()
    db.q('INSERT INTO MyVideoAsset (id, folder, kind, name, note, text, ext, size, thumb, status, todo, source, created, updated) '
         'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
         [aid, folder, kind, name, note, text, ext, size, thumb, status, json.dumps(todo, ensure_ascii=False) if todo else None, source, now, now])
    return public(get_asset(db, aid))


def _text(v):
    v = str(v or '')
    if not v.strip():
        raise ValueError('内容不能为空')
    if len(v) > TEXT_MAX:
        raise ValueError('文字太长（最多 20 万字）')
    return v


def add_text(db, kind, name, text, folder=None, note=None, source=None):
    if kind not in TEXT_KINDS:
        raise ValueError('只有提示词和 skill 能直接写文字')
    return _insert(db, kind, _name(name), _folder(db, folder), 'ready', text=_text(text), note=_note(note), ext='md', source=source)


def _note(v):
    return (str(v or '').strip()[:1000]) or None


def part_url_ok(u, local=False):
    """分块只认自己 R2 桶里的 parts/ 路径（Mac 会去下载它，不能让外面塞任意网址）。"""
    if local:
        return bool(re.fullmatch(r'local:[\w.-]+', str(u)))
    base = os.environ.get('R2_PUBLIC_URL', '').rstrip('/')
    return bool(base) and str(u).startswith(base + '/parts/') and bool(re.fullmatch(r'[0-9a-f]+\.part', str(u)[len(base) + 7:]))


def put_part(blob, data):
    if not data:
        raise ValueError('空文件')
    if len(data) > PART_MAX:
        raise ValueError('单块超过 4MB')
    return {'url': blob.put(f'myvideo/lib/{uuid.uuid4().hex}.part', data, 'application/octet-stream', ttl_days=1)}


def _file_meta(filename, parts, size, local):
    ext = str(filename or '').rsplit('.', 1)[-1].lower() if '.' in str(filename or '') else ''
    if not re.fullmatch(r'[a-z0-9]{1,8}', ext):
        ext = 'bin'
    if not isinstance(parts, list) or not 0 < len(parts) <= MAX_PARTS or not all(part_url_ok(u, local) for u in parts):
        raise ValueError('上传内容不完整，请重新上传')
    return ext, EXT_KIND.get(ext, 'other'), {'op': 'fetch', 'parts': parts, 'size': int(size or 0), 'ext': ext}


def add_file(db, filename, parts, size, folder=None, name=None, note=None, local=False):
    ext, kind, todo = _file_meta(filename, parts, size, local)
    base = str(filename).rsplit('/', 1)[-1]
    base = base.rsplit('.', 1)[0] if '.' in base else base
    return _insert(db, kind, _name((name or base)[:80]), _folder(db, folder), 'pending', note=_note(note), ext=ext, todo=todo, source='上传')


def replace_file(db, aid, filename, parts, size, local=False):
    a = get_asset(db, aid); ext, kind, todo = _file_meta(filename, parts, size, local)
    if a['kind'] in TEXT_KINDS:
        raise ValueError('文字素材请直接编辑内容')
    if kind != a['kind']:
        raise ValueError('换文件要换成同一类型（图片换图片、视频换视频）')
    if a.get('todo'):
        raise ValueError('这个素材正在处理，请稍后再换')
    db.q('UPDATE MyVideoAsset SET todo=?, error=NULL, updated=? WHERE id=?', [json.dumps(todo), time.time(), a['id']])
    return public(get_asset(db, aid))


def save_from_job(db, job, n, seg=None, name=None, folder=None, where='relay', hd=None):
    """把生成结果存进来：视频文件本来就在 Mac 上，不用手机再传。job 是 read_job 的结果，n 是第几个任务（从 0 起）。"""
    try:
        t = job['tasks'][int(n)]
        s = None if seg is None else t['segs'][int(seg)]
        h = None if hd is None else t['hd'][int(hd)]
    except (IndexError, KeyError, TypeError, ValueError):
        raise LookupError('找不到这条视频')
    if int(n) < 0 or (seg is not None and int(seg) < 0) or (h and (int(hd) < 0 or h['status'] != 'done')):
        raise LookupError('找不到这条视频')
    if t.get('status') != 'done':
        raise ValueError('这条视频还没生成好')
    title = ((job['params'].get('storyboard') or {}).get('title') or job['prompt'][:20]) + (f' 第{int(seg) + 1}段' if s else '') + (f' {h["name"]}' if h else '')
    src = f'生成 {job["id"]} · {t["name"]}'
    if not folder:   # 没指定就放进「成品」：动画放动画，其他放照片视频
        folder = section(db, '成品/动画' if (job.get('params') or {}).get('mode') == 'anime' else '成品/照片视频')
    return _insert(db, 'video', _name((name or title)[:80]), _folder(db, folder), 'pending', ext='mp4', source=src, note=_note(job['prompt'][:300]),
                   todo={'op': 'job', 'job': job['id'], 'n': int(n), 'seg': None if seg is None else int(seg), 'hd': None if hd is None else int(hd), 'where': where})


def save_plate(db, job, loc, name=None, folder=None, where='relay'):
    """把动画里画好的场景（空镜头）存进「场景」，下次做动画可以直接选。图在 Mac 上，由 Mac 复制过去。"""
    p = job.get('params') or {}
    f = (p.get('plates') or {}).get(str(loc))
    v = f and f.get('v') and f['v'][min(int(f.get('pick') or 0), len(f['v']) - 1)]
    if not v:
        raise LookupError('这个场景还没画好')
    l = next((x for x in (p.get('storyboard') or {}).get('locs') or [] if x.get('id') == loc), {})
    tag = {'C': ' C 手绘', 'A': ' A 精致3D'}.get(p.get('style_key'), ''); base = str(name or l.get('name') or '场景').strip()
    if tag and not re.search(r'[ _][AC](?:[ _](?:精致 ?3D|手绘))?$', base):   # 名字里写上画风，自动选场景时才不会把手绘用进 3D
        base = base[:80 - len(tag)] + tag
    return _insert(db, 'image', _name(base[:80]), _folder(db, folder or section(db, '场景')), 'pending', ext='jpg',
                   note=_note(l.get('desc')), source=f'动画 {job["id"]} · 场景 {loc}', todo={'op': 'plate', 'job': job['id'], 'loc': str(loc), 'where': where})


def edit_asset(db, aid, name=None, note=None, text=None, folder='='):
    a = get_asset(db, aid)
    new = dict(name=a['name'] if name is None else _name(name), note=a['note'] if note is None else _note(note), text=a['text'],
               folder=a['folder'] if folder == '=' else _folder(db, folder))
    if text is not None:
        if a['kind'] not in TEXT_KINDS:
            raise ValueError('只有提示词和 skill 能改文字')
        new['text'] = _text(text)
    db.q('UPDATE MyVideoAsset SET name=?, note=?, text=?, folder=?, updated=? WHERE id=?',
         [new['name'], new['note'], new['text'], new['folder'], time.time(), a['id']])
    return public(get_asset(db, aid))


def trash_asset(db, aid):
    a = get_asset(db, aid); now = time.time()
    db.q('UPDATE MyVideoAsset SET deleted=?, updated=? WHERE id=?', [now, now, a['id']])
    return {'id': a['id']}


def restore_asset(db, aid):
    """原文件夹已经没了就放回最外层。"""
    a = get_asset(db, aid, alive=False)
    f = a['folder'] if a['folder'] in {x['id'] for x in folders(db)} else None
    db.q('UPDATE MyVideoAsset SET deleted=NULL, folder=?, updated=? WHERE id=?', [f, time.time(), a['id']])
    return public(get_asset(db, aid))


def purge_asset(db, aid):
    """彻底删除，只对回收站里的生效。文字直接删行；文件由 Mac 删掉原文件后再删行。"""
    a = get_asset(db, aid, alive=False)
    if a.get('deleted') is None:
        raise ValueError('请先删除到回收站')
    if a['kind'] in TEXT_KINDS:
        db.q('DELETE FROM MyVideoAsset WHERE id=?', [a['id']])
    else:
        db.q('UPDATE MyVideoAsset SET todo=?, updated=? WHERE id=?', [json.dumps({'op': 'purge'}), time.time(), a['id']])
    return {'id': a['id']}


def open_asset(db, aid):
    """手机看原文件：没有有效链接就请 Mac 传一份。"""
    a = get_asset(db, aid)
    if a['kind'] in TEXT_KINDS or public(a)['url']:
        return public(a)
    if a['status'] != 'ready':
        raise ValueError(a.get('error') or '素材还在处理，请稍后再看')
    if not a.get('todo'):
        db.q('UPDATE MyVideoAsset SET todo=?, error=NULL, updated=? WHERE id=? AND todo IS NULL', [json.dumps({'op': 'publish'}), time.time(), a['id']])
    return public(get_asset(db, aid))


def check_refs(db, images, music=None, skills=None):
    """生成视频时引用的素材：必须存在、已就绪、类型对得上。images 里 dict 是素材，字符串是现传的照片。返回写进任务的 (music, skills)。"""
    for x in images:
        if isinstance(x, dict):
            a = get_asset(db, x.get('asset'))
            if a['kind'] not in ('image', 'video') or a['status'] != 'ready':
                raise ValueError(f'素材「{a["name"]}」不能当画面用，或还没处理好')
            if x.get('frame', 'first') not in ('first', 'last'):
                raise ValueError('视频素材只能取开头或结尾画面')
    m = None
    if music:
        a = get_asset(db, music)
        if a['kind'] != 'audio' or a['status'] != 'ready':
            raise ValueError(f'素材「{a["name"]}」不是可用的音频')
        m = {'id': a['id'], 'name': a['name']}
    sk = []
    for x in list(skills or [])[:3]:
        a = get_asset(db, x)
        if a['kind'] != 'skill':
            raise ValueError(f'素材「{a["name"]}」不是 skill')
        if len(a['text'] or '') > 30000:
            raise ValueError(f'skill「{a["name"]}」太长，用在视频里最多 3 万字')
        sk.append({'id': a['id'], 'name': a['name']})
    return m, sk


# ---------------- 一个入口，Vercel 和本机共用 ----------------
def handle_get(db, qs):
    g = lambda k, d='': qs.get(k, [d])[0]
    if g('id'):
        return public(get_asset(db, g('id'), alive=False))
    fs = ensure_sections(db)
    out = list_assets(db, g('folder'), g('q'), g('kind'), g('trash') == '1', int(g('offset', '0') or 0))
    out['folders'] = folders(db, fs)
    return out


def handle_post(db, req, local=False, find_job=None):
    op, aid, fid = req.get('op'), req.get('id'), req.get('folder')
    if op == 'folder_add':
        return add_folder(db, req.get('name'), req.get('parent'))
    if op == 'folder_edit':
        return edit_folder(db, aid, req.get('name'), req.get('parent', '='))
    if op == 'folder_delete':
        return delete_folder(db, aid)
    if op == 'add_text':
        return add_text(db, req.get('kind'), req.get('name'), req.get('text'), fid, req.get('note'), req.get('source'))
    if op == 'add_file':
        return add_file(db, req.get('filename'), req.get('parts'), req.get('size'), fid, req.get('name'), req.get('note'), local)
    if op == 'replace_file':
        return replace_file(db, aid, req.get('filename'), req.get('parts'), req.get('size'), local)
    if op == 'from_job':
        job = find_job(str(req.get('job') or ''))
        if not job:
            raise LookupError('找不到这个任务')
        return save_from_job(db, job, req.get('n'), req.get('seg'), req.get('name'), fid, 'local' if local else 'relay', req.get('hd'))
    if op == 'from_plate':
        job = find_job(str(req.get('job') or ''))
        if not job:
            raise LookupError('找不到这个任务')
        return save_plate(db, job, str(req.get('loc') or ''), req.get('name'), fid, 'local' if local else 'relay')
    if op == 'edit':
        return edit_asset(db, aid, req.get('name'), req.get('note'), req.get('text'), req.get('folder', '='))
    fn = {'delete': trash_asset, 'restore': restore_asset, 'purge': purge_asset, 'open': open_asset}.get(op)
    if not fn:
        raise ValueError('不支持的操作')
    return fn(db, aid)

"""一次性迁移（2026-12-19）：Vercel Blob 被停用（超免费额度），文件下载不了，用 Mac 本地原件传到 R2，
改写线上库（MyVideoJob / MyVideoAsset）里的旧链接；顺便把素材库原件全部备份到 R2 lib/<用户>/。
用法：python3 scripts/archive/2026-12-19-blob-to-r2.py blobs.json backup.json [--go]（不加 --go 只演练）"""
import json, os, re, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'api'), str(ROOT)]
os.chdir(ROOT)
import server
from maclib import mime
import _library as lib

blobs_file, backup_file = sys.argv[1], sys.argv[2]
GO = '--go' in sys.argv
db, store = server.RELAY_DB, server.RELAY_BLOB
assert db and store, '缺少 Turso / R2 配置'
PAT = re.compile(r'https://[a-z0-9]+\.public\.blob\.vercel-storage\.com/[^\s"\'\\]+')

idx = {}
for root in ('outputs', 'library', 'media', 'jobs'):
    for dp, _, fs in os.walk(root):
        for f in fs:
            idx.setdefault(f, []).append(Path(dp) / f)

def local_of(url, size=None):
    name = url.rsplit('/', 1)[-1]
    base = re.sub(r'-[A-Za-z0-9]{20,40}(\.\w+)$', r'\1', name)
    c = idx.get(base, [])
    same = [p for p in c if size is None or p.stat().st_size == size]
    return (same or c or [None])[0], base

blobs = {b['url']: b for b in json.load(open(blobs_file))}
jobs, _ = db.q('SELECT id, params, tasks, request_url FROM MyVideoJob')
assets, _ = db.q('SELECT * FROM MyVideoAsset')
json.dump({'jobs': jobs, 'assets': assets, 'at': time.time()}, open(backup_file, 'w'), ensure_ascii=False)
print('已备份', len(jobs), '个任务、', len(assets), '个素材 →', backup_file)

refs = set()
for r in jobs:
    for c in ('params', 'tasks', 'request_url'):
        refs |= set(PAT.findall(str(r.get(c) or '')))
lib_urls = {a['url'] for a in assets if a.get('url')}
todo = (refs | set(blobs)) - lib_urls
new, missing = {}, []
for u in sorted(todo):
    f, base = local_of(u, blobs.get(u, {}).get('size'))
    if not f:
        missing.append(u); continue
    ext = base.rsplit('.', 1)[-1].lower()
    ct = {'mp4': 'video/mp4', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png', 'json': 'application/json'}.get(ext, 'application/octet-stream')
    kind = u.split('/myvideo/', 1)[1].split('/', 1)[0] if '/myvideo/' in u else 'out'
    new[u] = store.put(f'myvideo/{kind}/{base}', f.read_bytes(), ct) if GO else f'(演练) {kind}/{base}'
    print('传', f, '→', new[u])
print('成片/分镜图：', len(new), '个已传；Mac 上也找不到原件的：', len(missing))
for u in missing:
    print('  缺', u)

n = 0
for r in jobs:
    sets, args = [], []
    for c in ('params', 'tasks', 'request_url'):
        v = r.get(c)
        if v and PAT.search(v):
            v2 = PAT.sub(lambda m: new.get(m.group(0), m.group(0)), v)
            if v2 != v:
                sets.append(f'{c}=?'); args.append(v2)
    if sets:
        n += 1
        if GO:
            db.q(f'UPDATE MyVideoJob SET {", ".join(sets)} WHERE id=?', args + [r['id']])
print('改写任务', n, '个')

# 素材库：没删的文件类素材全部传到 R2（长期保留）
m = 0
for a in assets:
    if a['kind'] in lib.TEXT_KINDS or a.get('deleted') is not None or a.get('status') != 'ready' or not a.get('ext'):
        continue
    f = Path('library') / f'{a["id"]}.{a["ext"]}'
    if not f.is_file():
        print('  素材原件不在 Mac 上', a['id']); continue
    if GO:
        url = store.put(f'myvideo/lib/{a.get("owner") or "shared"}/{a["id"]}.{a["ext"]}', f.read_bytes(), mime(a['ext']))
        db.q('UPDATE MyVideoAsset SET url=?, url_exp=? WHERE id=?', [url, time.time() + lib.OPEN_TTL_S, a['id']])
    m += 1
print('素材备份到 R2：', m, '个')

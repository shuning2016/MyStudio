"""任务队列（方案 B2）：手机提交 → Vercel 写队列 → Mac 取任务交给 Compass → 结果写回。
- 队列与状态：Turso 表 MyVideoJob / MyVideoWorker（素材库另有 MyVideoFolder / MyVideoAsset，登录另有 MyVideoLogin / MyVideoLoginLog；只碰这六张表，全部参数化）。
- 照片：Vercel Blob（随机文件名，Mac 取走后立即删除，1 天自动过期兜底）。
- Veo 等只能内网打开的视频：Mac 转存到 Blob（随机文件名，7 天自动过期）。
"""
import json, os, re, time
import requests

TABLES = ('MyVideoJob', 'MyVideoWorker', 'MyVideoFolder', 'MyVideoAsset', 'MyVideoLogin', 'MyVideoLoginLog')
BLOB_API = 'https://vercel.com/api/blob'


# ---------------- Turso（HTTP pipeline） ----------------
def check_tables(sql):
    """只允许访问 MyVideo 开头的六张表（这个库同时是 Fuofuo 家庭网站的正式库）。"""
    names = [n for n in re.findall(r'\b(?:FROM|INTO|UPDATE|JOIN|TABLE)\s+(?:IF\s+NOT\s+EXISTS\s+)?"?(\w+)', sql, re.I)
             if n.upper() not in ('SET', 'SELECT')]
    if not names or any(n not in TABLES for n in names):
        raise PermissionError('只允许访问 MyVideo 表：' + ','.join(names))


class Turso:
    def __init__(self, url, token):
        self.url = url.replace('libsql://', 'https://').rstrip('/') + '/v2/pipeline'
        self.h = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}

    def q(self, sql, args=()):
        check_tables(sql)
        conv = []
        for a in args:
            if a is None:
                conv.append({'type': 'null'})
            elif isinstance(a, bool) or isinstance(a, int):
                conv.append({'type': 'integer', 'value': str(int(a))})
            elif isinstance(a, float):
                conv.append({'type': 'float', 'value': a})
            else:
                conv.append({'type': 'text', 'value': str(a)})
        body = {'requests': [{'type': 'execute', 'stmt': {'sql': sql, 'args': conv}}, {'type': 'close'}]}
        r = requests.post(self.url, headers=self.h, json=body, timeout=20)
        r.raise_for_status()
        res = r.json()['results'][0]
        if res['type'] != 'ok':
            raise RuntimeError(str(res)[:300])
        rs = res['response']['result']
        cols = [c['name'] for c in rs['cols']]
        rows = [dict(zip(cols, [c.get('value') for c in row])) for row in rs['rows']]
        return rows, rs.get('affected_row_count', 0)


def turso_from_env(env=os.environ):
    url, tok = env.get('TURSO_DATABASE_URL', ''), env.get('TURSO_AUTH_TOKEN', '')
    return Turso(url, tok) if url and tok else None


# ---------------- 任务行 ----------------
def job_row_to_dict(r):
    return {'id': r['id'], 'created': float(r['created']), 'updated': float(r['updated']), 'status': r['status'],
            'prompt': r['prompt'], 'params': json.loads(r['params']), 'tasks': json.loads(r['tasks']), 'error': r.get('error')}


def worker_age(db):
    rows, _ = db.q("SELECT heartbeat FROM MyVideoWorker WHERE id='mac'")
    return (time.time() - float(rows[0]['heartbeat'])) if rows else None


def worker_note(db):
    """现在不能正常生成的原因（给页面顶部提示用），一切正常返回 ''。分清三种：程序没开、没连公司网络、AI 账号用不了。"""
    age = worker_age(db)
    if age is None or age >= 90:
        return '家里 Mac 上的生成程序没有在运行（和网络、账号无关）。可以先提交，任务会排队，程序启动后自动开始，那时才扣费。'
    rows, _ = db.q("SELECT info FROM MyVideoWorker WHERE id='mac'")
    try:
        d = json.loads(rows[0]['info'] or '{}')
    except (ValueError, TypeError, IndexError):
        return ''
    if d.get('blob'):
        return f'{d["blob"]}。视频和分镜图照样能做，都留在家里的 Mac 上，但手机暂时看不到；要到 Vercel 后台处理（升级或等额度重置）。'
    if d.get('ai'):
        return f'AI 写分镜暂时用不了：{d["ai"]}。现在提交会失败，先别提交。'
    if d.get('net') is False:
        return 'Mac 在线，但连不上公司网络（VPN 可能断了）。可以先写分镜，生成视频要等网络恢复。'
    return ''


# ---------------- Vercel Blob（HTTP） ----------------
class Blob:
    def __init__(self, token):
        self.token = token
        self.h = {'authorization': 'Bearer ' + token, 'x-api-version': '13', 'x-vercel-blob-store-id': token.split('_')[3]}

    def put(self, pathname, data, content_type, ttl_days=None):
        h = dict(self.h, **{'x-vercel-blob-access': 'public', 'x-content-type': content_type, 'x-add-random-suffix': '1'})
        if ttl_days:
            h['x-ttl-days'] = str(ttl_days)
        if len(data) <= 50 * 1024 * 1024:
            r = requests.put(f'{BLOB_API}/', params={'pathname': pathname}, headers=h, data=data, timeout=600)
            r.raise_for_status()
            return r.json()['url']
        return self._multipart(pathname, data, h)

    def _multipart(self, pathname, data, h, part=8 * 1024 * 1024):
        from urllib.parse import quote
        r = requests.post(f'{BLOB_API}/mpu', params={'pathname': pathname}, headers=dict(h, **{'x-mpu-action': 'create'}), timeout=60)
        r.raise_for_status()
        up = r.json(); key = quote(up['key'], safe=''); parts = []
        for i in range(0, len(data), part):
            n = i // part + 1
            r = requests.post(f'{BLOB_API}/mpu', params={'pathname': pathname}, data=data[i:i + part], timeout=600,
                              headers=dict(self.h, **{'x-mpu-action': 'upload', 'x-mpu-key': key,
                                                      'x-mpu-upload-id': up['uploadId'], 'x-mpu-part-number': str(n)}))
            r.raise_for_status()
            parts.append({'partNumber': n, 'etag': r.json()['etag']})
        r = requests.post(f'{BLOB_API}/mpu', params={'pathname': pathname}, json=parts, timeout=120,
                          headers=dict(h, **{'x-mpu-action': 'complete', 'x-mpu-key': key, 'x-mpu-upload-id': up['uploadId'],
                                             'content-type': 'application/json'}))
        r.raise_for_status()
        return r.json()['url']

    def delete(self, urls):
        if urls:
            requests.post(f'{BLOB_API}/delete', headers=dict(self.h, **{'content-type': 'application/json'}),
                          json={'urls': list(urls)}, timeout=30)


# ---------------- 本机版：同一套队列代码，存储换成本地 SQLite + 本地文件 ----------------
SCHEMA = ["CREATE TABLE IF NOT EXISTS MyVideoJob (id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, status TEXT NOT NULL, "
          "prompt TEXT NOT NULL, params TEXT NOT NULL, tasks TEXT NOT NULL, request_url TEXT, error TEXT)",
          "CREATE TABLE IF NOT EXISTS MyVideoWorker (id TEXT PRIMARY KEY, heartbeat REAL NOT NULL, info TEXT)",
          "CREATE TABLE IF NOT EXISTS MyVideoLogin (id TEXT PRIMARY KEY, owner TEXT NOT NULL, username TEXT, name TEXT, role TEXT, created REAL NOT NULL, seen REAL NOT NULL, ua TEXT)",
          "CREATE TABLE IF NOT EXISTS MyVideoLoginLog (at REAL NOT NULL, info TEXT NOT NULL, ua TEXT)"]


class LocalDB:
    """接口与 Turso.q 相同（返回 (行列表, 影响行数)），沿用表名保护。path=':memory:' 用于测试。"""
    def __init__(self, path):
        import sqlite3, threading
        self.c = sqlite3.connect(str(path), check_same_thread=False); self.c.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        from _library import SCHEMA as LIB_SCHEMA
        for s in SCHEMA + LIB_SCHEMA:
            self.c.execute(s)
        self.c.commit()
        from _owner import migrate
        migrate(self)

    def q(self, sql, args=()):
        check_tables(sql)
        with self.lock:
            cur = self.c.execute(sql, list(args)); self.c.commit()
            return [dict(r) for r in cur.fetchall()], cur.rowcount


class LocalBlob:
    """接口与 Blob 相同：照片请求存 req_dir（返回 local: 链接），成片放 out_dir（返回 /outputs/ 链接，本机服务直接播放）。"""
    def __init__(self, req_dir, out_dir):
        from pathlib import Path
        self.req, self.out = Path(req_dir), Path(out_dir)
        self.req.mkdir(parents=True, exist_ok=True); self.out.mkdir(parents=True, exist_ok=True)

    def put(self, pathname, data, content_type, ttl_days=None):
        name = pathname.rsplit('/', 1)[-1]
        if pathname.startswith('myvideo/out/'):
            f = self.out / name
            if not (f.exists() and f.stat().st_size == len(data)):
                f.write_bytes(data)
            return f'/outputs/{name}'
        (self.req / name).write_bytes(data)
        return f'local:{name}'

    def get(self, url):
        return (self.req / url.split(':', 1)[1]).read_bytes()

    def delete(self, urls):
        for u in urls:
            if u.startswith('local:'):
                (self.req / u.split(':', 1)[1]).unlink(missing_ok=True)

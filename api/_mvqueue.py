"""任务队列（方案 B2）：手机提交 → Vercel 写队列 → Mac 取任务交给 Compass → 结果写回。
- 队列与状态：Turso 表 MyVideoJob / MyVideoWorker（素材库另有 MyVideoFolder / MyVideoAsset，登录另有 MyVideoLogin / MyVideoLoginLog；Muse 账号交接另有 MyVideoMuse；只碰这七张表，全部参数化）。
- 云端文件一律放 Cloudflare R2 的 mystudio 桶（不放 Vercel）。随机文件名的公开链接，目录：
    out/<任务号>/…   成片、分镜图（长期保留）
    lib/<用户>/…     素材库原件（长期保留，链接带密钥派生的指纹，猜不到）
    req/ parts/ ref/ 照片请求、上传分块、参考视频（Mac 用完立即删；R2 规则 1 天自动删兜底）
"""
import json, os, re, time
import requests

TABLES = ('MyVideoJob', 'MyVideoWorker', 'MyVideoFolder', 'MyVideoAsset', 'MyVideoLogin', 'MyVideoLoginLog', 'MyVideoMuse', 'DiaryArt')   # DiaryArt：日记变漫画的交接单，表由 Fuofuo 建（见 diary.py）
BLOB_API = 'https://vercel.com/api/blob'


# ---------------- Turso（HTTP pipeline） ----------------
def check_tables(sql):
    """只允许访问 TABLES 里的这几张表（这个库同时是 Fuofuo 家庭网站的正式库）。"""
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
    """页面顶部提示：Mac / 网络 / AI 账号的问题，再加上 Muse 账号有没有来取任务。"""
    a, b = _mac_note(db), muse_note(db)
    return '；'.join(x for x in (a, b) if x)


def _sg_hm(t):
    """页面上的「几点」：按新加坡时间（Vercel 服务器是 UTC）。"""
    return time.strftime('%H:%M', time.gmtime(float(t) + 8 * 3600))


_MV = {}


def _muse_view(db):
    """同一次请求里 muse_note 和 muse_wake 都要：3 秒内复用一次查询。"""
    hit = _MV.get(id(db))
    if hit and hit[0] is db and time.time() - hit[1] < 3:
        return hit[2]
    from _museapp import queue_view
    v = queue_view(db); _MV.clear(); _MV[id(db)] = (db, time.time(), v)
    return v


def muse_note(db):
    """自己的 Muse 账号这边的状态：等额度（几点恢复）、额度恢复了该叫醒、Muse 半小时没响应、在等它来取。"""
    try:
        v = _muse_view(db)
    except Exception:
        return ''
    if not (v['waiting'] or v['working']):
        return ''
    seen = v['seen_s']
    lw = v.get('last_wake')
    sent = f'（{_sg_hm(lw)} 已发叫醒邮件）' if lw and time.time() - lw < 1800 else ''
    if sent and (v.get('wake_due') or v.get('no_reply') or (v['waiting'] and not v['working'] and not v.get('quota_back'))):
        return f'有 {v["waiting"] + v["working"]} 段在等 Muse 来取{sent}'
    if v.get('wake_due'):
        return '等 Muse 额度的那段，额度已经恢复：Muse 的定时任务在额度用完时会跳过，请发一封叫醒邮件让它接着做'
    if v.get('quota_back') and not v.get('ready'):
        return f'等 Muse 额度，{_sg_hm(v["quota_back"])} 恢复（同一段接着做，不会重复生成）'
    if v.get('no_reply'):
        return ('Muse 没响应：' + ('还从没来过' if seen is None else f'已经 {round(seen / 60)} 分钟没来过')
                + '，请发一封叫醒邮件，或打开 Muse 看看连接器和定时任务还在不在')
    if v['working']:
        return f'Muse 正在做 {v["working"]} 段' + (f'，还有 {v["waiting"]} 段在排队' if v['waiting'] else '')
    return f'有 {v["waiting"]} 段在等 Muse 账号来取：叫醒邮件发出后它会来，也会在下次定时检查时来'


def muse_wake(db):
    """页面上「发叫醒邮件」按钮用的 mailto 链接；没有在等的段、或没配置收件地址时为 None。"""
    try:
        from _museapp import wake_link
        v = _muse_view(db)
        return wake_link(db, v.get('first')) if v['waiting'] or v.get('no_reply') else None
    except Exception:
        return None


def _mac_note(db):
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
        return f'{d["blob"]}。视频和分镜图照样能做，都留在家里的 Mac 上，但手机暂时看不到。'
    if d.get('ai'):
        return f'AI 写分镜暂时用不了：{d["ai"]}。现在提交会失败，先别提交。'
    return ''   # 能不能连 Compass 不在顶部猜（Shuning 12-22 定）：真要用的那一步开始前查，连不上就写在那个任务上


# ---------------- Cloudflare R2（S3 接口，requests 手工签名，不加依赖） ----------------
R2_ENV = ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET', 'R2_PUBLIC_URL')
JOB_ID = re.compile(r'(\d{8}-\d{6}-[0-9a-f]{6})')


class R2:
    """接口与原来的 Blob 相同：put(路径, 字节, 类型, ttl_days) -> 公开链接；delete(链接列表)。
    路径沿用 myvideo/<类>/<名>，在这里换成桶里的结构化目录。ttl_days 不再用：临时目录由桶的生命周期规则清理。"""
    def __init__(self, account, key_id, secret, bucket, public_url):
        self.host = f'{account}.r2.cloudflarestorage.com'
        self.key_id, self.secret, self.bucket = key_id, secret, bucket
        self.public = public_url.rstrip('/')

    def key_for(self, pathname):
        import hmac, hashlib, secrets
        rest = pathname.split('/', 1)[1] if pathname.startswith('myvideo/') else pathname
        kind, _, name = rest.partition('/')
        stem, dot, ext = name.rpartition('.')
        if not dot:
            stem, ext = name, 'bin'
        rnd = secrets.token_hex(6)
        if kind == 'out':
            m = JOB_ID.search(name)
            return f'out/{m.group(1) if m else "misc"}/{stem}-{rnd}.{ext}'
        if kind == 'lib' and ext == 'part':
            return f'parts/{rnd}{secrets.token_hex(6)}.part'
        if kind == 'lib':   # 素材原件：同一素材每次是同一个地址（覆盖不堆积），指纹由密钥派生，外人猜不到
            fp = hmac.new(self.secret.encode(), rest.encode(), hashlib.sha256).hexdigest()[:16]
            return f'lib/{stem}-{fp}.{ext}'
        if kind in ('req', 'ref'):
            return f'{kind}/{stem}-{rnd}.{ext}'
        return f'misc/{stem}-{rnd}.{ext}'

    def _sign(self, method, key, headers):
        import hmac, hashlib, datetime
        from urllib.parse import quote
        now = datetime.datetime.now(datetime.timezone.utc)
        amz, day = now.strftime('%Y%m%dT%H%M%SZ'), now.strftime('%Y%m%d')
        path = '/' + self.bucket + '/' + quote(key, safe='/-_.~')
        h = {k.lower(): str(v).strip() for k, v in headers.items()}
        h.update({'host': self.host, 'x-amz-date': amz, 'x-amz-content-sha256': 'UNSIGNED-PAYLOAD'})
        names = sorted(h)
        canon = '\n'.join([method, path, '', ''.join(f'{k}:{h[k]}\n' for k in names), ';'.join(names), 'UNSIGNED-PAYLOAD'])
        scope = f'{day}/auto/s3/aws4_request'
        sts = '\n'.join(['AWS4-HMAC-SHA256', amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
        k = ('AWS4' + self.secret).encode()
        for part in (day, 'auto', 's3', 'aws4_request'):
            k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
        h['authorization'] = f'AWS4-HMAC-SHA256 Credential={self.key_id}/{scope}, SignedHeaders={";".join(names)}, Signature={sig}'
        return f'https://{self.host}{path}', h

    def put(self, pathname, data, content_type, ttl_days=None):
        key = self.key_for(pathname)
        url, h = self._sign('PUT', key, {'content-type': content_type})
        r = requests.put(url, headers=h, data=data, timeout=900)
        r.raise_for_status()
        from urllib.parse import quote
        return f'{self.public}/{quote(key, safe="/-_.~")}'

    def key_of(self, url):
        """自己桶里的链接 -> 键；别处的链接（旧 Vercel 链接、local:）返回 None。"""
        from urllib.parse import unquote
        u = str(url or '')
        return unquote(u[len(self.public) + 1:]) if u.startswith(self.public + '/') and '..' not in u else None

    def delete(self, urls):
        for u in urls or ():
            key = self.key_of(u)
            if key:
                url, h = self._sign('DELETE', key, {})
                try:
                    requests.delete(url, headers=h, timeout=30)
                except requests.RequestException:
                    pass   # 临时目录 1 天后桶规则会自动删


def store_from_env(env=os.environ):
    vals = [env.get(k, '') for k in R2_ENV]
    return R2(*vals) if all(vals) else None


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
    """接口与 R2 相同：照片请求存 req_dir（返回 local: 链接），成片放 out_dir（返回 /outputs/ 链接，本机服务直接播放）。"""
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

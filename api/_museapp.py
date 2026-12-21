"""用 Shuning 自己的 Muse 账号生成视频（工具名 museapp）。2026-12-21 加。

Muse（Meta 的个人 AI 助手）没有给个人账号的 API，也不能由我们登录。官方能走的路：
  在 Muse 里建一个「自定义连接器」指向这里的接口，再建一个「定时任务」，让 Muse 自己定时来取活。
流程：
  1. Mac 提交一段时，不调用 Compass，而是把首帧图传到 R2、在 MyVideoMuse 表里记一行（status=waiting）。
  2. Muse 调 GET /api/museapp?op=next：拿到提示词、首帧图链接、秒数、画幅，以及一个上传成片用的 R2 预签名地址；这一行变 working。
  3. Muse 用自己账号的 Muse Video 2 生成，把 mp4 用 HTTP PUT 传到 upload_url，再调 POST /api/museapp {op: done, id}。
     传不了文件时也可以 {op: done, id, video_url} 给一个公网能下载的链接。做不了就 {op: fail, id, error}。
  4. Mac 像查 Compass 一样查这一行，done 了就下载，后面照常拼接、配乐、复核。

接口密钥：不另设环境变量，由 R2 密钥派生（Vercel 和 Mac 都有 R2 密钥），只给这个接口用，换标签即可作废。
不花 Compass 的钱（用的是 Muse 账号的每周额度），所以报价里视频费是 0。
"""
import hashlib, hmac, json, os, re, secrets, time
from urllib.parse import quote

TOOL = 'museapp'
TABLE = 'MyVideoMuse'
SCHEMA = (f'CREATE TABLE IF NOT EXISTS {TABLE} (id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, status TEXT NOT NULL, '
          'prompt TEXT NOT NULL, image_url TEXT, duration INTEGER NOT NULL, ratio TEXT NOT NULL, result_key TEXT, video_url TEXT, '
          'claimed REAL, tries INTEGER NOT NULL DEFAULT 0, error TEXT, label TEXT)')
TOKEN_LABEL = b'mystudio-muse-bridge-v1'
WAIT_S = 48 * 3600        # Muse 定时来取，最长等两天；过了算失败（没扣 Compass 的钱）
RECLAIM_S = 2 * 3600      # Muse 取走两小时还没交：放回去让它下次再取
MAX_TRIES = 3
UPLOAD_TTL_S = 3 * 86400
ID_RE = re.compile(r'mu-[0-9a-f]{16}')


def token_from(secret):
    """接口密钥：R2 密钥派生，32 位十六进制。"""
    return hmac.new((secret or '').encode(), TOKEN_LABEL, hashlib.sha256).hexdigest()[:32] if secret else ''


def token_ok(header, secret):
    want = token_from(secret)
    got = (header or '').split(' ', 1)[1].strip() if (header or '').lower().startswith('bearer ') else (header or '').strip()
    return bool(want) and hmac.compare_digest(got, want)


def ensure(db):
    db.q(SCHEMA, [])


# ---------------- R2 预签名上传地址（SigV4 查询串签名） ----------------
def presign_put(r2, key, expires=UPLOAD_TTL_S, now=None):
    """给 Muse 一个直接 PUT 文件的地址：不经过 Vercel（函数请求体上限 4.5MB），文件多大都行。"""
    import datetime
    t = now or datetime.datetime.now(datetime.timezone.utc)
    amz, day = t.strftime('%Y%m%dT%H%M%SZ'), t.strftime('%Y%m%d')
    scope = f'{day}/auto/s3/aws4_request'
    path = '/' + r2.bucket + '/' + quote(key, safe='/-_.~')
    q = {'X-Amz-Algorithm': 'AWS4-HMAC-SHA256', 'X-Amz-Credential': f'{r2.key_id}/{scope}', 'X-Amz-Date': amz,
         'X-Amz-Expires': str(int(expires)), 'X-Amz-SignedHeaders': 'host'}
    cq = '&'.join(f'{quote(k, safe="-_.~")}={quote(v, safe="-_.~")}' for k, v in sorted(q.items()))
    canon = '\n'.join(['PUT', path, cq, f'host:{r2.host}\n', 'host', 'UNSIGNED-PAYLOAD'])
    sts = '\n'.join(['AWS4-HMAC-SHA256', amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = ('AWS4' + r2.secret).encode()
    for part in (day, 'auto', 's3', 'aws4_request'):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    return f'https://{r2.host}{path}?{cq}&X-Amz-Signature={sig}'


def public_of(r2, key):
    return f'{r2.public}/{quote(key, safe="/-_.~")}'


# ---------------- Mac 端：当成一个“视频工具”提交、查询 ----------------
class Bridge:
    """submit/check 和 _compass 的签名一样，worker 按工具名分流。db 必须是云端 Turso、blob 必须是 R2（Muse 在 Meta 的云上，只能访问公网）。"""
    def __init__(self, db, blob, crop=None):
        self.db, self.blob = db, blob
        self.crop = crop
        self.ready = False

    def _ensure(self):
        if not self.ready:
            ensure(self.db); self.ready = True

    def submit(self, base, token, task, prompt, ratio_req, images):
        from _core import RATIO_VAL
        if not (self.db and self.blob):
            return None, '没有配置云端队列（Turso + R2），Muse 账号拿不到任务', task.get('ratio')
        self._ensure()
        ratios = {k: v for k, v in RATIO_VAL.items() if v}
        ratio = ratio_req if ratio_req in ratios else task.get('ratio') if task.get('ratio') in ratios else None
        img_url = None
        if images:
            from _compass import crop_to, image_size
            if not ratio:
                w, h = image_size(images[0]); ratio = min(ratios, key=lambda k: abs(ratios[k] - w / h))
            data = (self.crop or crop_to)(images[0], ratios[ratio])
            img_url = self.blob.put('myvideo/misc/muse-first.jpg', data, 'image/jpeg', ttl_days=3)   # misc/：不受 ref/ 一天自动删的规则影响，Muse 可能隔天才来取
        ratio = ratio or '16:9'
        rid = 'mu-' + secrets.token_hex(8); now = time.time()
        label = f'{task.get("name") or "Muse"} 第 {int(task.get("seg", 0)) + 1} 段'
        self.db.q(f'INSERT INTO {TABLE} (id, created, updated, status, prompt, image_url, duration, ratio, label) VALUES (?,?,?,?,?,?,?,?,?)',
                  [rid, now, now, 'waiting', prompt, img_url, int(task['duration']), ratio, label])
        return rid, None, ratio

    def check(self, base, token, tool, rid):
        self._ensure()
        rows, _ = self.db.q(f'SELECT status, created, video_url, result_key, error FROM {TABLE} WHERE id=?', [rid])
        if not rows:
            return {'status': 'failed', 'usd': 0, 'error': 'Muse 交接记录不见了'}
        r = rows[0]
        if r['status'] == 'done':
            u = r.get('video_url') or (public_of(self.blob, r['result_key']) if r.get('result_key') else None)
            return {'status': 'done', 'video_url': u, 'usd': 0, 'internal': False}
        if r['status'] == 'failed':
            return {'status': 'failed', 'usd': 0, 'error': 'Muse 没做成：' + (r.get('error') or '没说原因')}
        if time.time() - float(r['created']) > WAIT_S:
            self.db.q(f"UPDATE {TABLE} SET status='failed', error=?, updated=? WHERE id=? AND status IN ('waiting','working')",
                      ['两天内 Muse 没来取或没交回', time.time(), rid])
            return {'status': 'failed', 'usd': 0, 'error': '两天内 Muse 没来取任务（看看 Muse 里的定时任务还在不在）。没有扣 Compass 的钱'}
        return {'status': 'running'}


def last_seen(db):
    """Muse 上次来取任务的时间（秒前）；从没来过返回 None。"""
    try:
        rows, _ = db.q("SELECT heartbeat FROM MyVideoWorker WHERE id='muse'")
        return time.time() - float(rows[0]['heartbeat']) if rows else None
    except Exception:
        return None


# ---------------- Vercel 端：给 Muse 调用的接口 ----------------
GUIDE = ('Each job is one short video clip. Generate it with Muse Video 2 from your own Muse account: use image_url as the FIRST FRAME '
         '(the clip must open exactly on that picture), follow prompt as the shot description, make it exactly duration seconds long, '
         'in aspect_ratio, 720p. Do not add text, captions, logos or music. Then upload the MP4 file with an HTTP PUT of the raw bytes to '
         'upload_url (header Content-Type: video/mp4), and call POST with {"op":"done","id":...}. If you cannot upload a file, call '
         'done with "video_url" set to a direct public download link of the MP4 instead. If the video cannot be made, call '
         '{"op":"fail","id":...,"error":"reason"}. After finishing one job, call next again until it returns job: null.')


def next_job(db, r2, now=None):
    """取一条活：先放回超时没交的，再按先来先做取一条 waiting，原子地改成 working。"""
    ensure(db); now = now or time.time()
    db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat',
         ['muse', now, '{}'])
    db.q(f"UPDATE {TABLE} SET status='waiting', updated=? WHERE status='working' AND claimed < ? AND tries < ?", [now, now - RECLAIM_S, MAX_TRIES])
    db.q(f"UPDATE {TABLE} SET status='failed', error=?, updated=? WHERE status='working' AND claimed < ? AND tries >= ?",
         [f'Muse 取走 {MAX_TRIES} 次都没交回', now, now - RECLAIM_S, MAX_TRIES])
    for _ in range(3):
        rows, _ = db.q(f"SELECT id, prompt, image_url, duration, ratio, label FROM {TABLE} WHERE status='waiting' ORDER BY created LIMIT 1", [])
        if not rows:
            return {'job': None, 'note': 'No work right now. Check again at the next scheduled run.'}
        r = rows[0]; key = f'ref/muse-out-{r["id"]}-{secrets.token_hex(6)}.mp4'
        _, n = db.q(f"UPDATE {TABLE} SET status='working', claimed=?, tries=tries+1, result_key=?, updated=? WHERE id=? AND status='waiting'",
                    [now, key, now, r['id']])
        if n == 1:
            left, _ = db.q(f"SELECT id FROM {TABLE} WHERE status='waiting'", [])
            return {'job': dict(id=r['id'], prompt=r['prompt'], image_url=r['image_url'], duration=int(r['duration']), aspect_ratio=r['ratio'],
                                resolution='720p', model='Muse Video 2', upload_url=presign_put(r2, key), upload_method='PUT',
                                title=r.get('label') or ''),
                    'more_waiting': len(left), 'instructions': GUIDE}
    return {'job': None, 'note': 'Busy, try again.'}


def finish(db, req, r2=None, now=None):
    ensure(db); now = now or time.time()
    rid = str(req.get('id') or '')
    if not ID_RE.fullmatch(rid):
        raise ValueError('id is not valid')
    op = req.get('op')
    if op == 'done':
        u = req.get('video_url')
        if u is not None and not (isinstance(u, str) and re.fullmatch(r'https://\S{8,1500}', u)):
            raise ValueError('video_url must be an https link')
        if u is None and r2 is not None:
            rows, _ = db.q(f'SELECT result_key FROM {TABLE} WHERE id=?', [rid])
            if rows and rows[0].get('result_key') and not _exists(r2, rows[0]['result_key']):
                raise ValueError('No file found at upload_url yet. PUT the MP4 bytes to upload_url first, or send video_url.')
        _, n = db.q(f"UPDATE {TABLE} SET status='done', video_url=?, error=NULL, updated=? WHERE id=? AND status IN ('working','waiting')", [u, now, rid])
    elif op == 'fail':
        err = str(req.get('error') or '')[:300] or 'no reason given'
        _, n = db.q(f"UPDATE {TABLE} SET status='failed', error=?, updated=? WHERE id=? AND status IN ('working','waiting')", [err, now, rid])
    else:
        raise ValueError('op must be done or fail')
    if n != 1:
        raise LookupError('job not found or already finished')
    return {'ok': True, 'id': rid, 'status': 'done' if op == 'done' else 'failed', 'next': 'Call GET ?op=next for more work.'}


def _exists(r2, key):
    import requests
    try:
        return requests.head(public_of(r2, key), timeout=10).status_code == 200
    except requests.RequestException:
        return True   # 查不了就不拦，Mac 下载时还会再验


def openapi(base_url):
    """给 Muse 建连接器用的接口说明。"""
    job = {'type': 'object', 'properties': {k: {'type': t} for k, t in (('id', 'string'), ('prompt', 'string'), ('image_url', 'string'), ('duration', 'integer'),
                                                                     ('aspect_ratio', 'string'), ('resolution', 'string'), ('model', 'string'),
                                                                     ('upload_url', 'string'), ('upload_method', 'string'), ('title', 'string'))}}
    return {
        'openapi': '3.0.3',
        'info': {'title': 'MyStudio video jobs for Muse', 'version': '1.0',
                 'description': 'Personal job queue. Muse picks up video clips to make with Muse Video 2 and hands the MP4 back. ' + GUIDE},
        'servers': [{'url': base_url}],
        'components': {'securitySchemes': {'bearer': {'type': 'http', 'scheme': 'bearer'}}},
        'security': [{'bearer': []}],
        'paths': {'/api/museapp': {
            'get': {'operationId': 'nextJob', 'summary': 'Take the next video job (job is null when there is nothing to do)',
                    'parameters': [{'name': 'op', 'in': 'query', 'required': True, 'schema': {'type': 'string', 'enum': ['next']}}],
                    'responses': {'200': {'description': 'next job', 'content': {'application/json': {'schema': {
                        'type': 'object', 'properties': {'job': job, 'more_waiting': {'type': 'integer'}, 'instructions': {'type': 'string'}}}}}}}},
            'post': {'operationId': 'finishJob', 'summary': 'Report a job as done (after uploading the MP4 to upload_url) or failed',
                     'requestBody': {'required': True, 'content': {'application/json': {'schema': {
                         'type': 'object', 'required': ['op', 'id'], 'properties': {
                             'op': {'type': 'string', 'enum': ['done', 'fail']}, 'id': {'type': 'string'},
                             'video_url': {'type': 'string', 'description': 'Only if the file could not be PUT to upload_url'},
                             'error': {'type': 'string'}}}}}},
                     'responses': {'200': {'description': 'ok'}}}}},
    }


def queue_view(db):
    """给页面看：现在有几段在等 Muse、Muse 上次来是什么时候。"""
    ensure(db)
    rows, _ = db.q(f"SELECT status, COUNT(*) AS n FROM {TABLE} WHERE status IN ('waiting','working') GROUP BY status", [])
    c = {r['status']: int(r['n']) for r in rows}
    age = last_seen(db)
    return dict(waiting=c.get('waiting', 0), working=c.get('working', 0), seen_s=None if age is None else round(age))

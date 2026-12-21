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
RECLAIM_S = 2 * 3600      # Muse 取走两小时还没交：放回去让它下次再取（不判失败，Shuning 12-21：不许卡住、不许切别的模型）
LIMIT_WAIT_S = 3600       # Muse 说额度 / 次数用完但没说几点恢复：一小时后再给它
PART_MAX = 3 * 1024 * 1024   # 分块上传每块上限（Vercel 请求体 4.5MB）
INBOX = os.path.expanduser(os.environ.get('MUSE_INBOX') or '~/Movies/MyStudio-Muse')   # Muse 的 Mac 版把成片存到这里，Mac 自动收走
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
    for col in ('not_before REAL', 'parts INTEGER', 'how TEXT'):
        try:
            db.q(f'ALTER TABLE {TABLE} ADD COLUMN {col}', [])
        except Exception as e:
            if 'duplicate' not in str(e).lower():
                raise


def part_key(rid, n):
    return f'ref/muse-part-{rid}-{int(n):03d}.bin'


def put_key(r2, key, data, ctype):
    """按指定的键写 R2（分块要能按编号找回来，不能用随机名）。"""
    import requests
    url, h = r2._sign('PUT', key, {'content-type': ctype})
    requests.put(url, headers=h, data=data, timeout=120).raise_for_status()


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
        """不会因为等太久判失败：没取就一直排着，额度用完就等它恢复。"""
        self._ensure()
        rows, _ = self.db.q(f'SELECT status, video_url, result_key, parts, how, not_before, error FROM {TABLE} WHERE id=?', [rid])
        if not rows:
            return {'status': 'failed', 'usd': 0, 'error': 'Muse 交接记录不见了'}
        r = rows[0]
        if r['status'] != 'failed':
            got = self._from_mac(rid)
            if got:
                return got
        if r['status'] == 'done':
            if r.get('how') == 'mac':
                return {'status': 'running'}   # Muse 说存到 Mac 了，但文件还没出现：接着等
            if r.get('parts'):
                return self._join(rid, int(r['parts']))
            u = r.get('video_url') or (public_of(self.blob, r['result_key']) if r.get('result_key') else None)
            return {'status': 'done', 'video_url': u, 'usd': 0, 'internal': False}
        if r['status'] == 'failed':
            return {'status': 'failed', 'usd': 0, 'error': 'Muse 没做成：' + (r.get('error') or '没说原因')}
        return {'status': 'running'}

    def _from_mac(self, rid):
        """Muse 的 Mac 版把成片存进收件文件夹：写完（5 秒没变）就传到 R2，当作交回。"""
        f = os.path.join(INBOX, rid + '.mp4')
        try:
            st = os.stat(f)
        except OSError:
            return None
        if time.time() - st.st_mtime < 5 or st.st_size < 1000:
            return None
        u = self.blob.put('myvideo/ref/muse-mac.mp4', open(f, 'rb').read(), 'video/mp4')
        self.db.q(f"UPDATE {TABLE} SET status='done', how='mac', video_url=?, updated=? WHERE id=?", [u, time.time(), rid])
        os.replace(f, f + '.taken')
        return {'status': 'done', 'video_url': u, 'usd': 0, 'internal': False}

    def _join(self, rid, n):
        """分块交回的：按编号取回拼成一个文件，再传一份完整的。"""
        import requests
        data = b''.join(requests.get(public_of(self.blob, part_key(rid, k)), timeout=120).content for k in range(1, n + 1))
        u = self.blob.put('myvideo/ref/muse-joined.mp4', data, 'video/mp4')
        self.db.q(f'UPDATE {TABLE} SET video_url=?, parts=NULL, updated=? WHERE id=?', [u, time.time(), rid])
        return {'status': 'done', 'video_url': u, 'usd': 0, 'internal': False}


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
         'in aspect_ratio, 720p. Do not add text, captions, logos or music. Hand the MP4 back by the FIRST way that works: '
         '(1) HTTP PUT the raw bytes to upload_url (Content-Type: video/mp4), then POST {"op":"done","id":...}. '
         '(2) Or split the file into pieces of at most 3 MB and POST each piece as raw bytes (Content-Type: application/octet-stream) to '
         '/api/museapp?op=part&id=<id>&n=<1,2,3...>, then POST {"op":"done","id":...,"parts":<count>}. '
         '(3) Or, on the Mac app, save the file as ~/Movies/MyStudio-Muse/<id>.mp4, then POST {"op":"done","id":...,"saved_to_mac":true}. '
         '(4) Or POST {"op":"done","id":...,"video_url":"<direct public https download link>"}. '
         'If your video quota or daily video limit is used up, do NOT give up: POST {"op":"fail","id":...,"kind":"limit",'
         '"retry_after_seconds":<seconds until it resets, if known>,"error":"<what Muse said>"} and the job will be offered again later. '
         'Only for a real refusal use {"op":"fail","id":...,"error":"reason"}. After one job, call next again until it returns job: null.')


def next_job(db, r2, now=None):
    """取一条活：先放回超时没交的，再按先来先做取一条 waiting，原子地改成 working。"""
    ensure(db); now = now or time.time()
    db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat',
         ['muse', now, '{}'])
    db.q(f"UPDATE {TABLE} SET status='waiting', updated=? WHERE status='working' AND claimed < ?", [now, now - RECLAIM_S])
    for _ in range(3):
        rows, _ = db.q(f"SELECT id, prompt, image_url, duration, ratio, label FROM {TABLE} WHERE status='waiting' AND (not_before IS NULL OR not_before <= ?) ORDER BY created LIMIT 1", [now])
        if not rows:
            later, _ = db.q(f"SELECT MIN(not_before) AS t FROM {TABLE} WHERE status='waiting' AND not_before > ?", [now])
            t = later[0].get('t') if later else None
            return {'job': None, 'note': 'No work right now. Check again at the next scheduled run.' + (f' Jobs waiting for your quota come back in {round((float(t) - now) / 60)} minutes.' if t else '')}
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
        parts = req.get('parts')
        mac = req.get('saved_to_mac') is True
        if parts is not None:
            if type(parts) is not int or not 1 <= parts <= 200:
                raise ValueError('parts must be the number of pieces you uploaded')
            if r2 is not None and not all(_exists(r2, part_key(rid, k)) for k in range(1, parts + 1)):
                raise ValueError('Some pieces are missing. Upload every piece with op=part first.')
        if u is None and parts is None and not mac and r2 is not None:
            rows, _ = db.q(f'SELECT result_key FROM {TABLE} WHERE id=?', [rid])
            if rows and rows[0].get('result_key') and not _exists(r2, rows[0]['result_key']):
                raise ValueError('No file found at upload_url yet. Use one of the four ways in the instructions to hand the MP4 back.')
        _, n = db.q(f"UPDATE {TABLE} SET status='done', video_url=?, parts=?, how=?, error=NULL, updated=? WHERE id=? AND status IN ('working','waiting')",
                    [u, parts, 'mac' if mac else ('parts' if parts else ('link' if u else 'put')), now, rid])
    elif op == 'fail' and (req.get('kind') == 'limit' or req.get('retry_after_seconds') is not None):
        try:
            wait = max(60, min(7 * 86400, float(req.get('retry_after_seconds') or LIMIT_WAIT_S)))
        except (TypeError, ValueError):
            wait = LIMIT_WAIT_S
        err = '额度用完，等它恢复：' + (str(req.get('error') or '')[:200] or 'Muse 没说原因')
        _, n = db.q(f"UPDATE {TABLE} SET status='waiting', not_before=?, error=?, updated=? WHERE id=? AND status IN ('working','waiting')", [now + wait, err, now, rid])
        if n != 1:
            raise LookupError('job not found or already finished')
        return {'ok': True, 'id': rid, 'status': 'waiting', 'retry_at': now + wait, 'next': 'This job will be offered again after your quota resets.'}
    elif op == 'fail':
        err = str(req.get('error') or '')[:300] or 'no reason given'
        _, n = db.q(f"UPDATE {TABLE} SET status='failed', error=?, updated=? WHERE id=? AND status IN ('working','waiting')", [err, now, rid])
    else:
        raise ValueError('op must be done or fail')
    if n != 1:
        raise LookupError('job not found or already finished')
    return {'ok': True, 'id': rid, 'status': 'done' if op == 'done' else 'failed', 'next': 'Call GET ?op=next for more work.'}


def put_part(db, r2, rid, n, data):
    ensure(db)
    if not ID_RE.fullmatch(str(rid or '')):
        raise ValueError('id is not valid')
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ValueError('n must be the piece number, starting at 1')
    if not 1 <= n <= 200:
        raise ValueError('n must be between 1 and 200')
    if not data or len(data) > PART_MAX:
        raise ValueError('each piece must be 1 byte to 3 MB')
    rows, _ = db.q(f"SELECT status FROM {TABLE} WHERE id=?", [rid])
    if not rows or rows[0]['status'] not in ('working', 'waiting'):
        raise LookupError('job not found or already finished')
    put_key(r2, part_key(rid, n), data, 'application/octet-stream')
    return {'ok': True, 'id': rid, 'n': n, 'bytes': len(data)}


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
            'post': {'operationId': 'finishJob', 'summary': 'Upload a piece of the MP4, or report a job as done, waiting for quota, or failed',
                     'parameters': [{'name': 'op', 'in': 'query', 'required': False, 'schema': {'type': 'string', 'enum': ['part']}},
                                    {'name': 'id', 'in': 'query', 'required': False, 'schema': {'type': 'string'}},
                                    {'name': 'n', 'in': 'query', 'required': False, 'schema': {'type': 'integer'}}],
                     'requestBody': {'required': True, 'content': {'application/json': {'schema': {
                         'type': 'object', 'required': ['op', 'id'], 'properties': {
                             'op': {'type': 'string', 'enum': ['done', 'fail']}, 'id': {'type': 'string'},
                             'video_url': {'type': 'string', 'description': 'Way 4: a direct public https download link of the MP4'},
                             'parts': {'type': 'integer', 'description': 'Way 2: how many pieces you uploaded with op=part'},
                             'saved_to_mac': {'type': 'boolean', 'description': 'Way 3: true if you saved ~/Movies/MyStudio-Muse/<id>.mp4 on the Mac'},
                             'kind': {'type': 'string', 'enum': ['limit'], 'description': 'Use limit when your quota or daily video limit is used up'},
                             'retry_after_seconds': {'type': 'number', 'description': 'With kind=limit: seconds until the limit resets, if known'},
                             'error': {'type': 'string'}}}},
                         'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary',
                             'description': 'Way 2: one piece of the MP4 (max 3 MB). Put op=part&id=<id>&n=<piece number from 1> in the query string.'}}}},
                     'responses': {'200': {'description': 'ok'}}}}},
    }


def queue_view(db):
    """给页面看：现在有几段在等 Muse、Muse 上次来是什么时候。"""
    ensure(db)
    rows, _ = db.q(f"SELECT status, COUNT(*) AS n FROM {TABLE} WHERE status IN ('waiting','working') GROUP BY status", [])
    c = {r['status']: int(r['n']) for r in rows}
    later, _ = db.q(f"SELECT MIN(not_before) AS t FROM {TABLE} WHERE status='waiting' AND not_before > ?", [time.time()])
    age = last_seen(db); t = later[0].get('t') if later else None
    return dict(waiting=c.get('waiting', 0), working=c.get('working', 0), seen_s=None if age is None else round(age), quota_back=float(t) if t else None)

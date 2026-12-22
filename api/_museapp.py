"""用 Shuning 自己的 Muse 账号生成视频（工具名 museapp）。2026-12-21 加，同日按实测要求重写。

Muse（Meta 的个人 AI 助手）没有给个人账号的 API，也不能由我们登录。只走一条路（Shuning 12-21 定：不自动操作 App、不用 Muse Code、
不切到 Compass）：在 Muse 里建「自定义连接器」指向这里的接口，Muse 被叫醒或定时检查时来取活，生成后交回。
流程：
  1. Mac 提交一段：首帧图传到 R2，在 MyVideoMuse 记一行（status=waiting）。任务号 mu-…… 全程不变。
  2. Muse 调 GET /api/museapp?op=next 取一条（变 working）。同一条已在做时不会再给第二次，所以重复叫醒、重复取不会重复生成。
     做到一半想再看一次任务内容：GET ?op=job&id=…（不改状态、不重新生成）。
  3. Muse 生成后按 instructions 交回，四种方式：put 直传 R2 预签名地址 / parts 经本接口分块 / mac 存到 Mac 收件夹 / link 公开链接。
     测试任务要求三种（put、parts、mac）各交一遍，每次带 sha256 和大小，Mac 逐条下载校验。
  4. 额度或次数用完：Muse 报 kind=limit，任务排回队里，记下恢复时间；到点需要再叫醒（Muse 的定时任务在额度用完时会跳过、不补跑）。
  5. Muse 取走 10 分钟还没报开始：同一任务号重新排队。已经开始、2 小时没有任何动静（报进度、上传都算心跳）：也重新排队。
所有阶段写进这一行的 events（带时间），scripts/muse_test.py 能按时间线打出来。

接口密钥：不另设环境变量，由 R2 密钥派生（Vercel 和 Mac 都有 R2 密钥），只给这个接口用，换标签即可作废。
不花 Compass 的钱（用的是 Muse 账号的额度），所以报价里视频费是 0。
叫醒：实测阶段由 Shuning 本人从已验证的 Gmail 手动发邮件给 Muse Mail；MyStudio 不发信、不碰他的邮箱凭证，只在页面上给出一个
写好标题和正文的邮件链接（mailto），点了由他自己的邮件 App 发出。收件地址存在 Turso（Mac 从本机 .env.local 写入），不进公开仓库。
"""
import hashlib, hmac, json, os, re, secrets, time
from urllib.parse import quote

TOOL = 'museapp'
TABLE = 'MyVideoMuse'
SCHEMA = (f'CREATE TABLE IF NOT EXISTS {TABLE} (id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, status TEXT NOT NULL, '
          'prompt TEXT NOT NULL, image_url TEXT, duration INTEGER NOT NULL, ratio TEXT NOT NULL, result_key TEXT, video_url TEXT, '
          'claimed REAL, tries INTEGER NOT NULL DEFAULT 0, error TEXT, label TEXT)')
COLUMNS = ('not_before REAL', 'parts INTEGER', 'how TEXT', 'test INTEGER', 'flags TEXT', 'events TEXT', 'beat REAL', 'deliveries TEXT')
TOKEN_LABEL = b'mystudio-muse-bridge-v1'
RECLAIM_S = 2 * 3600      # Muse 2 小时没有任何动静：同一任务号重新排队（不判失败，Shuning 12-21：不许卡住、不许切别的模型）
STALL_S = 600             # 取走后 10 分钟没报过任何进度（没开始生成）：重新排队，马上再叫醒（Shuning 2026-12-22：原来干等 2 小时）
STALL_MAX = 5             # 同一段最多这样快速放回几次，再往后按 RECLAIM_S，免得一直发邮件
LIMIT_WAIT_S = 3600       # Muse 说额度用完但没说几点恢复：一小时后再给它
SIM_LIMIT_S = 600         # 测试用的「模拟额度用完」：10 分钟后恢复
NO_REPLY_S = 1800         # 有活在等、Muse 半小时没来：页面提示「Muse 没响应」
PART_MAX = 3 * 1024 * 1024   # 分块上传每块上限（Vercel 请求体 4.5MB）
INBOX = os.path.expanduser(os.environ.get('MUSE_INBOX') or '~/Movies/MyStudio-Muse')   # Muse 的 Mac 版把成片存到这里，Mac 自动收走
UPLOAD_TTL_S = 3 * 86400
ID_RE = re.compile(r'mu-[0-9a-f]{16}')
WAYS = ('put', 'parts', 'mac', 'link')
TEST_WAYS = ('put', 'parts', 'mac')
STAGES = ('started', 'generating', 'generated', 'upload_start', 'upload_done', 'upload_failed', 'note')
WAKE_SUBJECT = 'MyStudio 取任务'


def token_from(secret):
    """接口密钥：R2 密钥派生，32 位十六进制。"""
    return hmac.new((secret or '').encode(), TOKEN_LABEL, hashlib.sha256).hexdigest()[:32] if secret else ''


def token_ok(header, secret):
    want = token_from(secret)
    got = (header or '').split(' ', 1)[1].strip() if (header or '').lower().startswith('bearer ') else (header or '').strip()
    return bool(want) and hmac.compare_digest(got, want)


import weakref
_READY = weakref.WeakSet()   # 同一个连接只建一次表（页面每分钟拉一次状态，不能每次都跑 8 条 ALTER）


def ensure(db):
    try:
        if db in _READY:
            return
    except TypeError:
        pass
    _ensure(db)
    try:
        _READY.add(db)
    except TypeError:
        pass


def _ensure(db):
    db.q(SCHEMA, [])
    for col in COLUMNS:
        try:
            db.q(f'ALTER TABLE {TABLE} ADD COLUMN {col}', [])
        except Exception as e:
            if 'duplicate' not in str(e).lower():
                raise


def _j(v, default):
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def _row(db, rid):
    rows, _ = db.q(f'SELECT * FROM {TABLE} WHERE id=?', [rid])
    if not rows:
        return None
    r = rows[0]
    r['flags'] = _j(r.get('flags'), {}); r['events'] = _j(r.get('events'), []); r['deliveries'] = _j(r.get('deliveries'), {})
    return r


def log(db, rid, what, at=None, **detail):
    """时间线：每个阶段一条（at 默认现在）。读出、追加、写回；同一条同时写的概率极小，丢一条也只影响日志。"""
    rows, _ = db.q(f'SELECT events FROM {TABLE} WHERE id=?', [rid])
    if not rows:
        return
    ev = _j(rows[0].get('events'), [])
    ev.append(dict(t=round(at or time.time(), 3), what=what, **{k: v for k, v in detail.items() if v is not None}))
    db.q(f'UPDATE {TABLE} SET events=? WHERE id=?', [json.dumps(ev[-200:], ensure_ascii=False), rid])


def _set(db, rid, **cols):
    keys = list(cols)
    vals = [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in cols.values()]
    db.q(f'UPDATE {TABLE} SET ' + ', '.join(f'{k}=?' for k in keys) + ' WHERE id=?', vals + [rid])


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


# ---------------- Mac 端：当成一个“视频工具”提交、查询；测试任务的校验 ----------------
class Bridge:
    """submit/check 和 _compass 的签名一样，worker 按工具名分流。db 必须是云端 Turso、blob 必须是 R2（Muse 在 Meta 的云上，只能访问公网）。"""
    def __init__(self, db, blob, crop=None, get=None):
        self.db, self.blob = db, blob
        self.crop = crop
        self.get = get
        self.ready = False
        import threading
        self.lock = threading.Lock()

    def _ensure(self):
        if not self.ready:
            ensure(self.db); self.ready = True

    def _fetch(self, url):
        if self.get:
            return self.get(url)
        import requests
        r = requests.get(url, timeout=300); r.raise_for_status(); return r.content

    def submit(self, base, token, task, prompt, ratio_req, images, test=None):
        """test：dict(ways=[...], sim_limit=bool) —— 测试任务（scripts/muse_test.py 用）。"""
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
            img_url = self.blob.put('myvideo/misc/muse-first.jpg', data, 'image/jpeg', ttl_days=3)   # misc/：不受 ref/ 一天自动删的规则影响
        ratio = ratio or '16:9'
        rid = 'mu-' + secrets.token_hex(8); now = time.time()
        label = (task.get('label') or f'{task.get("name") or "Muse"} 第 {int(task.get("seg", 0)) + 1} 段')
        flags = dict(test or {})
        self.db.q(f'INSERT INTO {TABLE} (id, created, updated, status, prompt, image_url, duration, ratio, label, test, flags, events, deliveries) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  [rid, now, now, 'waiting', prompt, img_url, int(task['duration']), ratio, label, 1 if test else 0,
                   json.dumps(flags), json.dumps([dict(t=round(now, 3), what='submitted', duration=int(task['duration']), test=bool(test), **flags)]), '{}'])
        return rid, None, ratio

    def check(self, base, token, tool, rid):
        """不会因为等太久判失败：没取就一直排着，额度用完就等它恢复。"""
        self._ensure()
        r = _row(self.db, rid)
        if not r:
            return {'status': 'failed', 'usd': 0, 'error': 'Muse 交接记录不见了'}
        if r['status'] == 'failed':
            return {'status': 'failed', 'usd': 0, 'error': 'Muse 没做成：' + (r.get('error') or '没说原因')}
        self.verify(rid)
        r = _row(self.db, rid)
        if r['status'] != 'done':
            return {'status': 'running'}
        good = [w for w in WAYS if (r['deliveries'].get(w) or {}).get('verified', {}).get('ok')]
        if not good:
            ds = list(r['deliveries'].values())
            if ds and all(d.get('failed') or (d.get('verified') and not d['verified'].get('ok')) for d in ds):
                why = '；'.join(f'{w}：' + (d.get('failed') or d['verified'].get('error') or '?') for w, d in r['deliveries'].items())
                return {'status': 'failed', 'usd': 0, 'error': 'Muse 交回的文件不能用（' + why + '）'}
            return {'status': 'running'}   # 交回了但还没校验通过（例如说存到 Mac 了、文件还没到）
        return {'status': 'done', 'video_url': r['deliveries'][good[0]]['verified']['url'], 'usd': 0, 'internal': False}

    def verify(self, rid):
        """把 Muse 报告交回的每条路各下载一遍：算 SHA256、大小、耗时，和 Muse 报的对比。Mac 收件夹里的文件也在这里收。
        worker 查询和 server 的巡查线程都会调，加锁免得同一个文件校验两遍。"""
        with self.lock:
            return self._verify(rid)

    def _verify(self, rid):
        r = _row(self.db, rid)
        if not r or r['status'] not in ('working', 'done', 'waiting'):
            return
        dl = r['deliveries']; changed = False
        f = os.path.join(INBOX, rid + '.mp4')
        if os.path.isfile(f) and 'mac' not in dl:   # Muse 存了文件但没报告：也收
            dl['mac'] = dict(reported_at=None, note='Muse 没报告，Mac 自己发现的'); changed = True
        for way, d in dl.items():
            if d.get('verified') or d.get('failed'):
                continue
            t0 = time.time()
            try:
                if way == 'put':
                    data = self._fetch(public_of(self.blob, r['result_key']))
                elif way == 'parts':
                    data = b''.join(self._fetch(public_of(self.blob, part_key(rid, k))) for k in range(1, int(d['parts']) + 1))
                elif way == 'mac':
                    if not os.path.isfile(f):
                        continue   # 还没到：下次再看
                    st = os.stat(f)
                    if time.time() - st.st_mtime < 5:
                        continue   # 还在写
                    data = open(f, 'rb').read()
                else:
                    data = self._fetch(d['video_url'])
            except Exception as e:
                d['verified'] = dict(ok=False, error=f'{type(e).__name__}: {str(e)[:160]}', at=time.time()); changed = True
                log(self.db, rid, 'verify_failed', way=way, error=d['verified']['error']); continue
            sha = hashlib.sha256(data).hexdigest(); ms = round((time.time() - t0) * 1000)
            want = (d.get('sha256') or '').lower() or None
            ok = len(data) > 1000 and (want is None or want == sha) and _is_video(data)
            url = None
            if ok:   # 给 Mac 下载、给页面播放的地址：直传和链接就用原地址，分块和 Mac 收件夹的拼好/收好再放一份到 R2
                url = (public_of(self.blob, r['result_key']) if way == 'put' else d['video_url'] if way == 'link'
                       else self.blob.put(f'myvideo/ref/muse-{way}.mp4', data, 'video/mp4'))
            if way == 'mac' and os.path.isfile(f):
                os.replace(f, f + '.taken')
            d['verified'] = dict(ok=ok, sha256=sha, size=len(data), ms=ms, matches_reported=None if want is None else want == sha, url=url, at=time.time())
            if not ok:
                d['verified']['error'] = 'SHA256 和 Muse 报的不一致' if want and want != sha else ('不是能播放的视频' if len(data) > 1000 else '文件太小')
            log(self.db, rid, 'verified', way=way, ok=ok, size=len(data), ms=ms, sha256=sha[:16], matches=d['verified']['matches_reported'])
            changed = True
        if changed:
            _set(self.db, rid, deliveries=dl, updated=time.time())
        if r['status'] == 'done' and not any(e['what'] == 'playable' for e in r['events']):
            good = [w for w in WAYS if (dl.get(w) or {}).get('verified', {}).get('ok')]
            if good:
                log(self.db, rid, 'playable', way=good[0], url=dl[good[0]]['verified']['url'])

    def watch(self):
        """server.py 每 15 秒调一次：校验测试任务的交回；额度恢复的时刻记一条「该再叫醒了」。"""
        self._ensure(); now = time.time()
        rows, _ = self.db.q(f"SELECT id, status, not_before, events, deliveries FROM {TABLE} WHERE status IN ('working','done','waiting') AND updated > ?", [now - 3 * 86400])
        for r in rows:
            ev = _j(r.get('events'), [])
            open_ways = [d for d in _j(r.get('deliveries'), {}).values() if not (d.get('verified') or d.get('failed'))]
            unplayed = r['status'] == 'done' and not any(e['what'] == 'playable' for e in ev)   # 最后一条路是「报失败」收尾时也要记可播放
            if r['status'] in ('working', 'done') and (open_ways or unplayed or os.path.isfile(os.path.join(INBOX, r['id'] + '.mp4'))):
                try:
                    self.verify(r['id'])
                except Exception as e:
                    log(self.db, r['id'], 'verify_error', error=str(e)[:160])
            nb = r.get('not_before')
            if r['status'] == 'waiting' and nb and float(nb) <= now and not any(e['what'] == 'wake_due' and e.get('for') == float(nb) for e in ev):
                log(self.db, r['id'], 'wake_due', **{'for': float(nb)})


def _is_video(data):
    """看文件头：MP4 / MOV 的 ftyp，或 WebM。"""
    return data[4:8] == b'ftyp' or data[:4] == b'\x1a\x45\xdf\xa3'


def last_seen(db):
    """Muse 上次来（取任务、报进度、上传）的时间（秒前）；从没来过返回 None。"""
    try:
        rows, _ = db.q("SELECT heartbeat FROM MyVideoWorker WHERE id='muse'")
        return time.time() - float(rows[0]['heartbeat']) if rows else None
    except Exception:
        return None


def _seen(db, now, rid=None):
    db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat', ['muse', now, '{}'])
    if rid:
        db.q(f'UPDATE {TABLE} SET beat=? WHERE id=?', [now, rid])


# ---------------- Vercel 端：给 Muse 调用的接口 ----------------
GUIDE = ('Each job is one short video clip. Generate it ONCE with Muse Video 2 from your own Muse account: use image_url as the FIRST FRAME '
         '(the clip must open exactly on that picture), follow prompt as the shot description, make it exactly duration seconds long, '
         'in aspect_ratio, 720p. Do not add text, captions, logos or music. '
         'If you already generated the video for this job id earlier, do NOT generate it again: just hand back the file you have. '
         'Report progress with POST {"op":"progress","id":...,"stage":"generating"|"generated"|"upload_start"|"upload_done"|"upload_failed","way":...} '
         '(send "started" or "generating" right after you take a job: a job with no report within 10 minutes goes back to the queue; '
         'then report at least every 30 minutes while working). '
         'Hand the MP4 back by the ways listed in hand_back. The ways are: '
         'put = HTTP PUT the raw bytes to upload_url (Content-Type: video/mp4); '
         'parts = split the file into pieces of at most 3 MB and POST each piece as raw bytes (Content-Type: application/octet-stream) to '
         '/api/museapp?op=part&id=<id>&n=<1,2,3...>; '
         'mac = on the Mac app, save the file as ~/Movies/MyStudio-Muse/<id>.mp4 (create a new file; never delete or overwrite anything); '
         'link = give a direct public https download link. '
         'After each way, POST {"op":"done","id":...,"way":"put"|"parts"|"mac"|"link","sha256":"<sha256 hex of the MP4>","size_bytes":<size>} '
         '(plus "parts":<count> for parts, "video_url" for link). If one way fails, report it with stage upload_failed and that way, then try the next. '
         'If your video quota or daily video limit is used up, do NOT give up: POST {"op":"fail","id":...,"kind":"limit",'
         '"retry_after_seconds":<seconds until it resets, if known>,"error":"<what Muse said>"}; the job comes back later with the same id. '
         'Only for a real refusal use {"op":"fail","id":...,"error":"reason"}. Never delete files, never send email, never pay for anything. '
         'After one job, call next again until it returns job: null.')


def _is_test(r):
    """云端库把整数读回成字符串（'0' 也是真），所以按数字判断。"""
    try:
        return int(r.get('test') or 0) == 1
    except (TypeError, ValueError):
        return False


def _payload(db, r2, r, now):
    """把一行变成给 Muse 的任务说明。上传地址每次都是同一个键：重复交只会覆盖同一个文件。"""
    ways = list(r['flags'].get('ways') or []) or ['put', 'parts', 'mac', 'link']
    left, _ = db.q(f"SELECT COUNT(*) AS n FROM {TABLE} WHERE status='waiting' AND (not_before IS NULL OR not_before <= ?)", [now])
    hb = (['ALL of these, one after another, using the SAME file: ' + ', '.join(ways)] if r['flags'].get('ways')
          else ['the FIRST of these that works: put, parts, mac, link'])
    return {'job': dict(id=r['id'], prompt=r['prompt'], image_url=r['image_url'], duration=int(r['duration']), aspect_ratio=r['ratio'],
                        resolution='720p', model='Muse Video 2', title=r.get('label') or '', test=_is_test(r),
                        upload_url=presign_put(r2, r['result_key']), upload_method='PUT',
                        parts_url=f'/api/museapp?op=part&id={r["id"]}&n=<n>', mac_path=f'~/Movies/MyStudio-Muse/{r["id"]}.mp4',
                        hand_back=hb[0], ways=ways, already_delivered=sorted(r['deliveries'])),
            'more_waiting': int(left[0]['n']) if left else 0, 'instructions': GUIDE}


def _started(r):
    """这次取走以后，Muse 报过进度或交过东西没有。"""
    t0 = float(r.get('claimed') or 0)
    return any(e['t'] >= t0 - .01 and e['what'] in STAGES + ('part_first', 'delivered') for e in _j(r.get('events'), []))


def requeue_stalled(db, now=None):
    """取走却没动静的放回队里（同一任务号），返回放回的任务号。Muse 来取活时、Mac 每 15 秒巡查时都会跑。"""
    now = now or time.time(); out = []
    rows, _ = db.q(f"SELECT id, claimed, beat, events FROM {TABLE} WHERE status='working' AND COALESCE(beat, claimed) < ?", [now - STALL_S])
    for r in rows:
        quick = sum(e['what'] == 'requeued' and e.get('stall') is True for e in _j(r.get('events'), []))
        stall = not _started(r) and quick < STALL_MAX
        old = now - (STALL_S if stall else RECLAIM_S)
        _, n = db.q(f"UPDATE {TABLE} SET status='waiting', updated=? WHERE id=? AND status='working' AND COALESCE(beat, claimed) < ?", [now, r['id'], old])
        if n == 1:
            log(db, r['id'], 'requeued', at=now, why='取走 10 分钟没开始' if stall else '2 小时没有心跳', stall=stall); out.append(r['id'])
    return out


def next_job(db, r2, now=None):
    """取一条活。正在做的不会再给（不会重复生成）；没动静的同一任务号放回队里（见 requeue_stalled）；测试任务可模拟一次额度用完。"""
    ensure(db); now = now or time.time()
    _seen(db, now)
    requeue_stalled(db, now)
    for _ in range(10):
        rows, _ = db.q(f"SELECT id FROM {TABLE} WHERE status='waiting' AND (not_before IS NULL OR not_before <= ?) ORDER BY created LIMIT 1", [now])
        if not rows:
            later, _ = db.q(f"SELECT MIN(not_before) AS t FROM {TABLE} WHERE status='waiting' AND not_before > ?", [now])
            t = later[0].get('t') if later else None
            return {'job': None, 'note': 'No work right now.' + (f' Jobs waiting for your quota come back in {round((float(t) - now) / 60)} minutes.' if t else '')}
        r = _row(db, rows[0]['id'])
        if r['flags'].get('sim_limit') and not r['flags'].get('sim_done'):   # 测试：第一次来取时当作额度用完
            fl = dict(r['flags'], sim_done=True)
            _, n = db.q(f"UPDATE {TABLE} SET not_before=?, flags=?, error=?, updated=? WHERE id=? AND status='waiting'",
                        [now + SIM_LIMIT_S, json.dumps(fl), '额度用完（测试模拟）', now, r['id']])
            if n == 1:
                log(db, r['id'], 'sim_limit', at=now, back_at=now + SIM_LIMIT_S)
            continue
        key = r.get('result_key') or f'ref/muse-out-{r["id"]}-{secrets.token_hex(6)}.mp4'
        _, n = db.q(f"UPDATE {TABLE} SET status='working', claimed=?, beat=?, tries=tries+1, result_key=?, error=NULL, updated=? WHERE id=? AND status='waiting'",
                    [now, now, key, now, r['id']])
        if n == 1:
            log(db, r['id'], 'claimed', at=now, tries=int(r.get('tries') or 0) + 1)
            r = _row(db, r['id'])
            return _payload(db, r2, r, now)
    return {'job': None, 'note': 'Busy, try again.'}


def get_job(db, r2, rid, now=None):
    """Muse 想再看一次手上这条的说明：不改状态、不重新给，只算一次心跳。"""
    ensure(db); now = now or time.time()
    if not ID_RE.fullmatch(str(rid or '')):
        raise ValueError('id is not valid')
    r = _row(db, rid)
    if not r:
        raise LookupError('job not found')
    if r['status'] != 'working':
        return {'job': None, 'status': r['status'], 'note': 'This job is not yours to work on right now' + (' (already done).' if r['status'] == 'done' else '.')}
    _seen(db, now, rid)
    return _payload(db, r2, r, now)


def progress(db, req, now=None):
    ensure(db); now = now or time.time()
    rid = str(req.get('id') or '')
    if not ID_RE.fullmatch(rid):
        raise ValueError('id is not valid')
    stage = req.get('stage')
    if stage not in STAGES:
        raise ValueError('stage must be one of ' + ', '.join(STAGES))
    way = req.get('way')
    if way is not None and way not in WAYS:
        raise ValueError('way must be one of ' + ', '.join(WAYS))
    r = _row(db, rid)
    if not r:
        raise LookupError('job not found')
    if r['status'] == 'waiting' and r.get('claimed') and not r.get('not_before'):   # 刚被放回队里它却开始做了：还算它的，别再给第二次
        db.q(f"UPDATE {TABLE} SET status='working', updated=? WHERE id=? AND status='waiting'", [now, rid])
    _seen(db, now, rid)
    log(db, rid, stage, at=now, way=way, note=str(req.get('note') or '')[:200] or None)
    if stage == 'upload_failed' and way:
        dl = r['deliveries']; dl.setdefault(way, {})['failed'] = str(req.get('note') or 'no reason given')[:200]
        _set(db, rid, deliveries=dl, updated=now); _maybe_done(db, rid, now)
    return {'ok': True, 'id': rid, 'stage': stage}


def _maybe_done(db, rid, now):
    """测试任务：要求的几条路都交过（或报了失败）才算完成。"""
    r = _row(db, rid)
    need = r['flags'].get('ways') or []
    if r['status'] == 'working' and all(w in r['deliveries'] for w in need) and any(not d.get('failed') for d in r['deliveries'].values()):
        _, n = db.q(f"UPDATE {TABLE} SET status='done', updated=? WHERE id=? AND status='working'", [now, rid])
        if n == 1:
            log(db, rid, 'done', at=now, ways=sorted(r['deliveries']))


def finish(db, req, r2=None, now=None):
    ensure(db); now = now or time.time()
    rid = str(req.get('id') or '')
    if not ID_RE.fullmatch(rid):
        raise ValueError('id is not valid')
    op = req.get('op')
    r = _row(db, rid)
    if not r:
        raise LookupError('job not found')
    if op == 'done':
        if r['status'] == 'done' and not r['flags'].get('ways'):
            return {'ok': True, 'id': rid, 'status': 'done', 'note': 'Already done. Nothing more to do for this job.'}   # 重复交回：不算错
        if r['status'] not in ('working', 'done') and not (r['status'] == 'waiting' and r.get('claimed')):   # 放回队里以后才交来的也收
            raise LookupError('This job is not checked out to you. Call next first.')
        u = req.get('video_url'); parts = req.get('parts'); mac = req.get('saved_to_mac') is True
        way = req.get('way') or ('mac' if mac else 'parts' if parts is not None else 'link' if u else 'put')
        if way not in WAYS:
            raise ValueError('way must be one of ' + ', '.join(WAYS))
        sha = req.get('sha256')
        if sha is not None and not (isinstance(sha, str) and re.fullmatch(r'[0-9a-fA-F]{64}', sha)):
            raise ValueError('sha256 must be 64 hex characters')
        if way == 'link' and not (isinstance(u, str) and re.fullmatch(r'https://\S{8,1500}', u)):
            raise ValueError('video_url must be an https link')
        if way == 'parts':
            if type(parts) is not int or not 1 <= parts <= 200:
                raise ValueError('parts must be the number of pieces you uploaded')
            if r2 is not None and not all(_exists(r2, part_key(rid, k)) for k in range(1, parts + 1)):
                raise ValueError('Some pieces are missing. Upload every piece with op=part first.')
        if way == 'put' and r2 is not None and r.get('result_key') and not _exists(r2, r['result_key']):
            raise ValueError('No file found at upload_url yet. PUT the MP4 bytes to upload_url first, or use another way.')
        dl = r['deliveries']
        dl[way] = dict(reported_at=now, sha256=(sha or '').lower() or None, size=req.get('size_bytes'), parts=parts, video_url=u if way == 'link' else None)
        _set(db, rid, deliveries=dl, updated=now, how=way, error=None); _seen(db, now, rid)
        log(db, rid, 'delivered', at=now, way=way, size=req.get('size_bytes'), sha256=(sha or '')[:16] or None)
        if r['flags'].get('ways'):
            _maybe_done(db, rid, now)
            left = [w for w in r['flags']['ways'] if w not in dl]
            return {'ok': True, 'id': rid, 'way': way, 'still_to_do': left, 'next': 'Hand back by the remaining ways.' if left else 'All ways done. Call next.'}
        _, n = db.q(f"UPDATE {TABLE} SET status='done', updated=? WHERE id=? AND status IN ('working','waiting')", [now, rid])
        if n == 1:
            log(db, rid, 'done', at=now, ways=[way])
        return {'ok': True, 'id': rid, 'status': 'done', 'next': 'Call next for more work.'}
    if op == 'fail' and (req.get('kind') == 'limit' or req.get('retry_after_seconds') is not None):
        try:
            wait = max(60, min(7 * 86400, float(req.get('retry_after_seconds') or LIMIT_WAIT_S)))
        except (TypeError, ValueError):
            wait = LIMIT_WAIT_S
        err = '额度用完，等它恢复：' + (str(req.get('error') or '')[:200] or 'Muse 没说原因')
        _, n = db.q(f"UPDATE {TABLE} SET status='waiting', not_before=?, error=?, updated=? WHERE id=? AND status IN ('working','waiting')", [now + wait, err, now, rid])
        if n != 1:
            raise LookupError('job not found or already finished')
        _seen(db, now, rid); log(db, rid, 'limit', at=now, back_at=now + wait, said=str(req.get('error') or '')[:160] or None)
        return {'ok': True, 'id': rid, 'status': 'waiting', 'retry_at': now + wait, 'next': 'This job will be offered again after your quota resets. Do not generate it until then.'}
    if op == 'fail':
        err = str(req.get('error') or '')[:300] or 'no reason given'
        _, n = db.q(f"UPDATE {TABLE} SET status='failed', error=?, updated=? WHERE id=? AND status IN ('working','waiting')", [err, now, rid])
        if n != 1:
            raise LookupError('job not found or already finished')
        log(db, rid, 'failed', at=now, error=err[:160])
        return {'ok': True, 'id': rid, 'status': 'failed'}
    raise ValueError('op must be done, fail or progress')


def put_part(db, r2, rid, n, data, now=None):
    ensure(db); now = now or time.time()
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
    rows, _ = db.q(f"SELECT status, claimed FROM {TABLE} WHERE id=?", [rid])
    if not rows or not (rows[0]['status'] in ('working', 'done') or rows[0]['status'] == 'waiting' and rows[0]['claimed']):
        raise LookupError('This job is not checked out to you. Call next first.')
    put_key(r2, part_key(rid, n), data, 'application/octet-stream')
    _seen(db, now, rid)
    if n == 1:
        log(db, rid, 'part_first', at=now, bytes=len(data))
    return {'ok': True, 'id': rid, 'n': n, 'bytes': len(data)}


def _exists(r2, key):
    import requests
    try:
        return requests.head(public_of(r2, key), timeout=10).status_code == 200
    except requests.RequestException:
        return True   # 查不了就不拦，Mac 下载时还会再验


def handle_post(db, r2, req):
    return progress(db, req) if req.get('op') == 'progress' else finish(db, req, r2)


def openapi(base_url):
    """给 Muse 建连接器用的接口说明。"""
    s = lambda t, d=None: dict(type=t, **({'description': d} if d else {}))
    job = {'type': 'object', 'properties': {k: s(t) for k, t in (('id', 'string'), ('prompt', 'string'), ('image_url', 'string'), ('duration', 'integer'),
                                                                     ('aspect_ratio', 'string'), ('resolution', 'string'), ('model', 'string'), ('title', 'string'),
                                                                     ('upload_url', 'string'), ('upload_method', 'string'), ('parts_url', 'string'),
                                                                     ('mac_path', 'string'), ('hand_back', 'string'), ('test', 'boolean'))}}
    q = lambda name, enum=None, t='string', req=False: {'name': name, 'in': 'query', 'required': req, 'schema': dict(type=t, **({'enum': enum} if enum else {}))}
    return {
        'openapi': '3.0.3',
        'info': {'title': 'MyStudio video jobs for Muse', 'version': '2.0',
                 'description': 'Personal job queue. Muse picks up video clips to make with Muse Video 2 and hands the MP4 back. ' + GUIDE},
        'servers': [{'url': base_url}],
        'components': {'securitySchemes': {'bearer': {'type': 'http', 'scheme': 'bearer'}}},
        'security': [{'bearer': []}],
        'paths': {'/api/museapp': {
            'get': {'operationId': 'getJob', 'summary': 'op=next takes the next job (job is null when there is nothing to do); op=job&id=… shows the job you already hold again',
                    'parameters': [q('op', ['next', 'job'], req=True), q('id')],
                    'responses': {'200': {'description': 'job', 'content': {'application/json': {'schema': {
                        'type': 'object', 'properties': {'job': job, 'more_waiting': s('integer'), 'instructions': s('string'), 'note': s('string')}}}}}}},
            'post': {'operationId': 'reportJob', 'summary': 'Report progress, upload one piece of the MP4 (op=part in the query), hand back by one way, report quota limit, or fail',
                     'parameters': [q('op', ['part']), q('id'), q('n', t='integer')],
                     'requestBody': {'required': True, 'content': {'application/json': {'schema': {
                         'type': 'object', 'required': ['op', 'id'], 'properties': {
                             'op': s('string', 'progress, done or fail'), 'id': s('string'),
                             'stage': s('string', 'With op=progress: ' + ', '.join(STAGES)),
                             'way': s('string', 'put, parts, mac or link'),
                             'sha256': s('string', 'With op=done: SHA-256 hex of the MP4 you handed back'),
                             'size_bytes': s('integer', 'With op=done: size of the MP4 in bytes'),
                             'parts': s('integer', 'With way=parts: how many pieces you uploaded'),
                             'video_url': s('string', 'With way=link: a direct public https download link'),
                             'kind': s('string', 'With op=fail: limit when your quota or daily video limit is used up'),
                             'retry_after_seconds': s('number', 'With kind=limit: seconds until the limit resets, if known'),
                             'note': s('string'), 'error': s('string')}}},
                         'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary',
                             'description': 'One piece of the MP4 (max 3 MB). Put op=part&id=<id>&n=<piece number from 1> in the query string.'}}}},
                     'responses': {'200': {'description': 'ok'}}}}},
    }


# ---------------- 页面提示：等额度、该叫醒、Muse 没响应 ----------------
def mail_cfg(db):
    try:
        rows, _ = db.q("SELECT info FROM MyVideoWorker WHERE id='muse_cfg'")
        return _j(rows[0]['info'], {}) if rows else {}
    except Exception:
        return {}


def save_mail_cfg(db, mail):
    """Mac 启动时把 Muse Mail 地址（.env.local 的 MUSE_MAIL）写进库：页面要用，又不能写进公开仓库。"""
    if mail:
        db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET info=excluded.info',
             ['muse_cfg', time.time(), json.dumps({'mail': mail})])


def wake_link(db, rid=None):
    """写好标题和正文的邮件链接：Shuning 在手机上点开，用他自己已验证的 Gmail 发出。MyStudio 不发信。"""
    mail = mail_cfg(db).get('mail')
    if not mail:
        return None
    body = (f'任务号：{rid}\n' if rid else '') + '请调用 MyStudio 连接器的 nextJob（GET /api/museapp?op=next），按返回的 instructions 完成。这个任务号已经做过的，不要重新生成。'
    return f'mailto:{mail}?subject={quote(WAKE_SUBJECT)}&body={quote(body)}'


def queue_view(db, now=None):
    """给页面看：几段在等、在做，Muse 上次来是什么时候，额度几点恢复，是不是该再叫醒。"""
    now = now or time.time()
    sql = f"SELECT id, status, created, not_before, claimed, beat, events FROM {TABLE} WHERE status IN ('waiting','working') ORDER BY created"
    try:
        rows, _ = db.q(sql, [])
    except Exception:   # 表还没建或缺新列：补上再查
        _ensure(db); rows, _ = db.q(sql, [])
    waiting = [r for r in rows if r['status'] == 'waiting']
    working = [r for r in rows if r['status'] == 'working']
    nb = lambda r: float(r['not_before']) if r.get('not_before') else None
    later = [nb(r) for r in waiting if nb(r) and nb(r) > now]
    ready = [r for r in waiting if not nb(r) or nb(r) <= now]
    due = [r for r in ready if nb(r)]   # 额度恢复回来的
    age = last_seen(db)
    seen_at = None if age is None else now - age
    wake_due = any(seen_at is None or seen_at < nb(r) for r in due)
    since = lambda r: max(float(r['created']), nb(r) or 0)   # 从什么时候起在等 Muse 来
    no_reply = (any(now - since(r) >= NO_REPLY_S and (seen_at is None or seen_at < since(r) or now - seen_at >= NO_REPLY_S) for r in ready)
                or any(now - float(r.get('beat') or r['claimed']) >= NO_REPLY_S for r in working))
    first = (due or ready or waiting or working or [None])[0]
    wakes = [e['t'] for r in rows for e in _j(r.get('events'), []) if e.get('what') == 'wake_sent']
    return dict(last_wake=max(wakes) if wakes else None, waiting=len(waiting), working=len(working), ready=len(ready), seen_s=None if age is None else round(age),
                quota_back=min(later) if later else None, wake_due=wake_due, no_reply=no_reply, first=first['id'] if first else None)

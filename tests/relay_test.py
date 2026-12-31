"""方案 B2 队列的本地端到端测试：真 SQLite + 假 Blob + 假 Compass，不连任何外部服务。
运行：python3 tests/relay_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, sqlite3, sys, tempfile, threading, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, 'api')); sys.path.insert(0, os.path.join(ROOT, 'tests'))
os.environ.setdefault('MAX_JOB_USD', '30')
os.environ['INTERNAL_HOST_SUFFIXES'] = 'corp-internal.example'
from _enqueue import enqueue          # noqa: E402  Vercel 端入队逻辑
from _job import read_job               # noqa: E402  Vercel 端查询逻辑
import worker                          # noqa: E402  Mac 端取件员
from _mvqueue import check_tables        # noqa: E402

SCHEMA = ["CREATE TABLE MyVideoJob (id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, status TEXT NOT NULL, prompt TEXT NOT NULL, params TEXT NOT NULL, tasks TEXT NOT NULL, request_url TEXT, error TEXT)",
          "CREATE TABLE MyVideoWorker (id TEXT PRIMARY KEY, heartbeat REAL NOT NULL, info TEXT)"]


class FakeDB:
    """接口与 _mvqueue.Turso.q 相同；沿用它的表名保护。"""
    def __init__(self):
        self.c = sqlite3.connect(':memory:', check_same_thread=False); self.c.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        for s in SCHEMA: self.c.execute(s)
        self.c.execute('ALTER TABLE MyVideoJob ADD COLUMN owner TEXT'); from _stop import ensure; ensure(self)   # 正式库里没有这一列时，取件员启动会这样补上

    def q(self, sql, args=()):
        check_tables(sql)
        with self.lock:
            cur = self.c.execute(sql, list(args)); self.c.commit()
            return [dict(r) for r in cur.fetchall()], cur.rowcount


class FakeBlob:
    def __init__(self): self.files = {}; self.deleted = []
    def put(self, pathname, data, ct, ttl_days=None):
        url = f'https://blob.test/{pathname}?ttl={ttl_days}'; self.files[url] = data; return url
    def delete(self, urls):
        for u in urls: self.files.pop(u, None); self.deleted.append(u)


class FakeCompass:
    def __init__(self): self.submitted = []; self.checks = {}
    def submit(self, base, token, task, prompt, ratio, images):
        self.submitted.append((task['tool'], len(images)))
        if task['tool'] == 'seedance':
            return None, '提交被拒（HTTP 400）：模拟', task['ratio']
        return f'tid-{task["tool"]}-{task["n"]}', None, '16:9' if task['tool'] == 'veo' else task['ratio']
    def check(self, base, token, tool, tid):
        n = self.checks[tid] = self.checks.get(tid, 0) + 1
        if n < 2: return {'status': 'running'}
        url = 'https://files.corp-internal.example/v.mp4' if tool == 'veo' else 'https://cos.example.com/k.mp4'
        return {'status': 'done', 'video_url': url, 'usd': 1.23}


from media_fixture import sample_mp4   # noqa: E402  用 ffmpeg 生成的真 mp4（2 秒），分段截帧/拼接要用


def http_get_factory(blob):
    def get(u):
        if u in blob.files: return blob.files[u]
        return sample_mp4()
    return get


ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def real_jpeg():   # 提交前会按画幅裁图，所以要真图片
    import subprocess
    from pipeline import ffmpeg_bin
    f = os.path.join(tempfile.mkdtemp(), 'a.jpg')
    subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=600x800', '-frames:v', '1', f], check=True)
    return open(f, 'rb').read()
img = 'data:image/jpeg;base64,' + base64.b64encode(real_jpeg()).decode()
db, blob, cp = FakeDB(), FakeBlob(), FakeCompass()
out = tempfile.mkdtemp()
mk = lambda: worker.Worker(db, blob, 'https://compass.test', 'tok', out, http_get=http_get_factory(blob),
                           submit=cp.submit, check=cp.check, poll_s=0, check_s=0, log=lambda *a: None)

# 1 入队
req = {'prompt': '鸭川三人散步', 'tools': ['seedance', 'kling', 'veo'], 'resolution': '1080p', 'duration': 10, 'ratio': '3:4', 'count': 1, 'images': [img, img]}
job = enqueue(dict(req), db, blob)
row = db.q('SELECT status, request_url FROM MyVideoJob WHERE id=?', [job['id']])[0][0]
check('入队：状态 queued、照片进了 Blob', row['status'] == 'queued' and row['request_url'] in blob.files, job['id'])
for bad, why in [({**req, 'prompt': ' '}, '空提示词'), ({**req, 'resolution': '4k', 'duration': 30, 'count': 4}, '超预算'),
                 ({**req, 'tools': ['kling'], 'images': []}, '可灵无照片'), ({**req, 'images': ['data:image/jpeg;base64,%%%']}, '坏照片')]:
    try: enqueue(dict(bad), db, blob); check('拒绝' + why, False)
    except ValueError: check('拒绝' + why, True)

# 2 两个取件员同时抢 → 只有一个接单
w1, w2 = mk(), mk()
claimed = []
def grab(w): 
    rows, _ = db.q("SELECT id FROM MyVideoJob WHERE status='queued'", [])
    for r in rows:
        _, n = db.q("UPDATE MyVideoJob SET status='claimed', updated=? WHERE id=? AND status='queued'", [time.time(), r['id']])
        if n == 1: claimed.append(w)
ts = [threading.Thread(target=grab, args=(w,)) for w in (w1, w2)]
[t.start() for t in ts]; [t.join() for t in ts]
check('并发抢单：只有 1 个成功', len(claimed) == 1, f'成功 {len(claimed)} 个')
db.q("UPDATE MyVideoJob SET status='queued' WHERE id=?", [job['id']])   # 放回去走正常流程

# 3 正常处理
w1.tick()
for _ in range(1200):   # 发布前多了电影化后期，给足时间
    w1.heartbeat()   # 正式循环每几秒报一次在线；限流后这里要跑两分钟，只报开头那次会过期（90 秒）
    if not w1.active: break
    time.sleep(0.05)
j = read_job(db, job['id'])
by = {t['tool']: t for t in j['tasks']}
check('照片取走后从 Blob 删除', row['request_url'] in blob.deleted)
check('照片按顺序交给模型（2 张作首尾帧；Veo 第 2 段用上一段最后一帧）', cp.submitted == [('seedance', 2), ('kling', 2), ('veo', 2), ('veo', 1)], str(cp.submitted))
check('Seedance 提交被拒 → failed、不重试', by['seedance']['status'] == 'failed' and [s for s, _ in cp.submitted].count('seedance') == 1)
check('可灵：限时签名链接也转存到 Blob（7 天）', by['kling']['status'] == 'done' and by['kling']['video'].startswith('https://blob.test/myvideo/out/') and 'ttl=7' in by['kling']['video'])
check('Veo：内网链接转存到 Blob（7 天）', by['veo']['status'] == 'done' and by['veo']['video'].startswith('https://blob.test/myvideo/out/') and 'ttl=7' in by['veo']['video'])
check('本机各存一份视频', all(os.path.exists(by[k]['local']) for k in ('kling', 'veo')))
check('实际费用写回（Veo 两段相加）', by['kling'].get('usd_actual') == 1.23 and by['veo'].get('usd_actual') == 2.46)
check('Veo 两段拼成一条', by['veo']['progress'] == '2/2' and abs(by['veo']['actual_duration'] - 4) < 0.3, str(by['veo'].get('actual_duration')))
check('任务整体 done、Mac 在线', j['status'] == 'done' and j['worker_online'] is True)

# 4 重启：提交到一半（无任务 ID）→ unknown，不重提；已有 ID 的继续查
before = len(cp.submitted)
job2 = enqueue({**req, 'tools': ['kling', 'veo'], 'duration': 8}, db, blob)
tasks = json.loads(db.q('SELECT tasks FROM MyVideoJob WHERE id=?', [job2['id']])[0][0]['tasks'])
tasks[0]['segs'][0].update(status='submitting'); tasks[1]['segs'][0].update(status='running', task_id='tid-veo-9')
tasks[0]['status'] = tasks[1]['status'] = 'running'
db.q("UPDATE MyVideoJob SET status='running', tasks=? WHERE id=?", [json.dumps(tasks), job2['id']])
w3 = mk(); w3.resume()
for _ in range(1200):   # 发布前多了电影化后期，给足时间
    if not w3.active: break
    time.sleep(0.05)
j2 = read_job(db, job2['id']); by2 = {t['tool']: t for t in j2['tasks']}
check('重启：提交中断的标 unknown', by2['kling']['status'] == 'unknown')
check('重启：没有重新提交任何任务', len(cp.submitted) == before, f'新增提交 {len(cp.submitted) - before}')
check('重启：已有 ID 的继续查到完成', by2['veo']['status'] == 'done')

# 5 表名保护
try: db.q('SELECT * FROM User', []); check('拒绝访问其他表', False)
except PermissionError: check('拒绝访问其他表', True)

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

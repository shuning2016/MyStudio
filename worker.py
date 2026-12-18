"""Mac 端取件员（方案 B2）：从 Turso 队列取手机提交的任务，用本机能访问的 Compass 提交、查询，结果写回队列。
由 server.py 自动启动（配置了 TURSO_* 与 BLOB_READ_WRITE_TOKEN 时），也可单独运行：python3 worker.py

防扣费规则（与本机版一致）：
- 抢任务用条件更新（status 仍为 queued 才改成 claimed），同一任务只会被处理一次。
- 生成按段进行（见 pipeline.py）：每段提交前先写 submitting，拿到任务 ID 立刻写回；提交失败不重试。
- 重启时：有任务 ID 的段继续查询；停在 submitting 且没有 ID 的标成 unknown，不重新提交。
- 照片从云端取走后立即删除云端那份；Mac 本地缓存到任务结束（重启后还能接着提交后面的段），结束即删。
"""
import base64, json, os, shutil, sys, threading, time, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'api'))
from _compass import submit as compass_submit, check as compass_check  # noqa: E402
from pipeline import Pipeline, blob_publisher  # noqa: E402

FINAL = ('done', 'failed', 'unknown')


class Worker:
    def __init__(self, db, blob, base, token, outdir, http_get=None, submit=compass_submit, check=compass_check,
                 poll_s=5, check_s=15, log=print):
        import requests
        self.db, self.blob, self.base, self.token = db, blob, base, token
        self.out = Path(outdir); self.out.mkdir(exist_ok=True)
        self.get = http_get or (lambda u: requests.get(u, timeout=600).content)
        self.submit, self.check = submit, check
        self.poll_s, self.check_s, self.log = poll_s, check_s, log
        self.active = set(); self.lock = threading.Lock(); self.last_beat = 0
        self.pipe = Pipeline(base=base, token=token, submit=submit, check=check, get=self.get, outdir=self.out,
                             publish=blob_publisher(blob, log), log=log, check_s=check_s)

    # ---------- 数据库 ----------
    def save(self, job):
        job['updated'] = time.time()
        st = job['status']
        self.db.q('UPDATE MyVideoJob SET status=?, tasks=?, updated=?, error=? WHERE id=?',
                  [st, json.dumps(job['tasks'], ensure_ascii=False), job['updated'], job.get('error'), job['id']])

    def heartbeat(self, force=False):
        if force or time.time() - self.last_beat > 30:
            self.db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) '
                      'ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat, info=excluded.info',
                      ['mac', time.time(), json.dumps({'active': len(self.active)})])
            self.last_beat = time.time()

    def load(self, jid):
        rows, _ = self.db.q('SELECT id, created, updated, status, prompt, params, tasks, request_url, error FROM MyVideoJob WHERE id=?', [jid])
        r = rows[0]
        return {'id': r['id'], 'status': r['status'], 'prompt': r['prompt'], 'params': json.loads(r['params']),
                'tasks': json.loads(r['tasks']), 'request_url': r.get('request_url'), 'error': r.get('error')}

    # ---------- 主循环 ----------
    def resume(self):
        """接着处理重启前没做完的任务（段落级的防重提由 pipeline 负责）。"""
        rows, _ = self.db.q("SELECT id FROM MyVideoJob WHERE status IN ('claimed','running')", [])
        for r in rows:
            self.start(self.load(r['id']), images=None)

    def tick(self):
        self.heartbeat()
        rows, _ = self.db.q("SELECT id FROM MyVideoJob WHERE status='queued' ORDER BY created LIMIT 3", [])
        for r in rows:
            _, n = self.db.q("UPDATE MyVideoJob SET status='claimed', updated=? WHERE id=? AND status='queued'", [time.time(), r['id']])
            if n == 1:
                job = self.load(r['id'])
                self.log('取到任务', job['id'], [t['name'] for t in job['tasks']])
                self.start(job, images=self.fetch_images(job))

    def fetch_images(self, job):
        url = job.get('request_url')
        if not url:
            return []
        data = json.loads(self.get(url))
        try:
            self.blob.delete([url])   # 家庭照片不在云端多留
        except Exception:
            pass
        return [base64.b64decode(u.split(',', 1)[1]) for u in data.get('images', [])]

    def start(self, job, images):
        with self.lock:
            if job['id'] in self.active:
                return
            self.active.add(job['id'])
        threading.Thread(target=self.run_job, args=(job, images), daemon=True).start()

    def run_job(self, job, images):
        try:
            self.process(job, images)
        except Exception as e:
            job['error'] = f'Mac 处理出错：{type(e).__name__}: {e}'[:300]
            self.log(traceback.format_exc())
            try:
                self.save(job)
            except Exception:
                pass
        finally:
            with self.lock:
                self.active.discard(job['id'])

    # ---------- 单个任务 ----------
    def cache_dir(self, job):
        return self.out / '.req' / job['id']

    def process(self, job, images):
        p = job['params']
        d = self.cache_dir(job)
        if images is not None:
            d.mkdir(parents=True, exist_ok=True)
            for i, b in enumerate(images):
                (d / f'img{i + 1:02d}.jpg').write_bytes(b)
        elif d.exists():   # 重启：从 Mac 本地缓存取回照片
            images = [f.read_bytes() for f in sorted(d.glob('img*.jpg'))]
        job['status'] = 'running'
        self.pipe.run(job['id'], job['tasks'], job['prompt'], p['ratio'], images, save=lambda: self.save(job),
                      audio=p.get('audio', True), n_img=p.get('n_images'))
        ok = [t for t in job['tasks'] if t['status'] == 'done']
        job['status'] = 'done' if ok else 'failed'
        self.save(job)
        shutil.rmtree(d, ignore_errors=True)
        self.log('任务结束', job['id'], [(t['name'], t['status'], t.get('actual_duration')) for t in job['tasks']])

    def loop(self, stop=None):
        self.heartbeat(force=True)
        self.resume()
        while not (stop and stop.is_set()):
            try:
                self.tick()
            except Exception as e:
                self.log('队列检查出错', type(e).__name__, str(e)[:200])
            time.sleep(self.poll_s)


def from_env(env, base, token, outdir, log=print):
    """server.py 用：配置齐全才返回 Worker。"""
    from _mvqueue import turso_from_env, Blob
    db = turso_from_env(env)
    bt = env.get('BLOB_READ_WRITE_TOKEN')
    if not (db and bt and base and token):
        return None
    return Worker(db, Blob(bt), base, token, outdir, log=log)


if __name__ == '__main__':
    import server   # 复用 server.py 读配置的逻辑
    w = from_env(server.RELAY_ENV, server.BASE, server.TOKEN, server.OUTS)
    if not w:
        sys.exit('缺少 TURSO_* / BLOB_READ_WRITE_TOKEN / Compass 配置')
    print('取件员已启动，每 5 秒检查一次队列')
    w.loop()

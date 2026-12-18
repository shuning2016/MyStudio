"""Mac 端取件员（方案 B2）：从 Turso 队列取手机提交的任务，用本机能访问的 Compass 提交、查询，结果写回队列。
由 server.py 自动启动（配置了 TURSO_* 与 BLOB_READ_WRITE_TOKEN 时），也可单独运行：python3 worker.py

防扣费规则（与本机版一致）：
- 抢任务用条件更新（status 仍为 queued 才改成 claimed），同一任务只会被处理一次。
- 每个子任务提交前先写 submitting，拿到任务 ID 立刻写回；提交失败不重试。
- 重启时：有任务 ID 的继续查询；停在 submitting 且没有 ID 的标成 unknown，不重新提交。
"""
import base64, json, os, sys, threading, time, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'api'))
from _compass import submit as compass_submit, check as compass_check, is_internal  # noqa: E402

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
        rows, _ = self.db.q("SELECT id FROM MyVideoJob WHERE status IN ('claimed','running')", [])
        for r in rows:
            job = self.load(r['id'])
            changed = False
            for t in job['tasks']:
                if t['status'] == 'submitting' and not t.get('task_id'):
                    t['status'] = 'unknown'; changed = True
                    t['error'] = '提交途中 Mac 程序中断，是否已建任务未知；为防重复扣费不再重提'
                elif t['status'] == 'queued':   # 还没轮到提交就中断了：这部分没有提交过，可以继续
                    pass
            if changed:
                self.save(job)
            self.start(job, images=None)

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
    def process(self, job, images):
        p = job['params']
        job['status'] = 'running'
        for t in job['tasks']:
            if t['status'] != 'queued':
                continue
            if images is None:   # 重启后照片已删，无法补提：如实标失败
                t['status'] = 'failed'; t['error'] = 'Mac 重启前还没提交，照片已不在云端，请重新生成'
                continue
            t['status'] = 'submitting'; self.save(job)
            try:
                tid, err, ratio = self.submit(self.base, self.token, t, job['prompt'], p['ratio'], images)
            except Exception as e:   # 网络异常：是否已建任务未知，不重提
                tid, err, ratio = None, f'提交时网络出错，是否已建任务未知：{type(e).__name__}', t['ratio']
                t['status'] = 'unknown'; t['error'] = err; self.save(job); continue
            t['ratio'] = ratio
            if tid:
                t.update(task_id=tid, status='running', submitted_at=time.time(), error=None)
            else:
                t.update(status='failed', error=err)
            self.save(job)

        while any(t['status'] == 'running' for t in job['tasks']):
            for t in job['tasks']:
                if t['status'] != 'running':
                    continue
                try:
                    r = self.check(self.base, self.token, t['tool'], t['task_id'])
                except Exception as e:
                    t['error'] = f'查询暂时出错，稍后重试：{type(e).__name__}'; continue
                if r['status'] == 'running':
                    continue
                t['usd_actual'] = r.get('usd')
                if r['status'] == 'failed':
                    t.update(status='failed', error=r.get('error')); continue
                self.deliver(job, t, r['video_url'])
            self.save(job)
            if any(t['status'] == 'running' for t in job['tasks']):
                time.sleep(self.check_s)

        ok = [t for t in job['tasks'] if t['status'] == 'done']
        job['status'] = 'done' if ok else 'failed'
        self.save(job)
        self.log('任务结束', job['id'], [(t['name'], t['status']) for t in job['tasks']])

    def deliver(self, job, t, url):
        """本机存一份，并一律转存到 Blob（7 天自动删除）给手机看：
        Compass 内网链接外网打不开；可灵（12 小时）、Seedance 的原始链接是限时签名，过期就看不了。
        公网链接转存失败时退回原链接（至少当下能看）；内网链接转存失败则报错。"""
        data = self.get(url)
        local = self.out / f'{job["id"]}_{t["tool"]}_{t["n"]}.mp4'
        local.write_bytes(data)
        try:
            t['video'] = self.blob.put(f'myvideo/out/{local.name}', data, 'video/mp4', ttl_days=7)
            t['rehosted'] = True
        except Exception as e:
            if is_internal(url):
                raise
            self.log('转存失败，先给原链接（会过期）', job['id'], t['tool'], type(e).__name__, str(e)[:120])
            t['video'] = url
        t.update(status='done', local=str(local), finished_at=time.time(), error=None)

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

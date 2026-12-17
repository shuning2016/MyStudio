"""GET /api/job?id=… — 查询一个任务的进度（手机每隔几秒调用）。"""
import os, sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
sys.path.insert(0, os.path.dirname(__file__))
from _http import send  # noqa: E402
from _auth import allowed, WORKER_STALE_S  # noqa: E402


def read_job(db, jid):
    from _mvqueue import job_row_to_dict, worker_age
    rows, _ = db.q('SELECT id, created, updated, status, prompt, params, tasks, error FROM MyVideoJob WHERE id=?', [jid])
    if not rows:
        return None
    j = job_row_to_dict(rows[0])
    age = worker_age(db)
    j['worker_online'] = age is not None and age < WORKER_STALE_S
    return j


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not allowed(self):
            return send(self, 401, {'error': '家庭口令不对'})
        jid = parse_qs(urlparse(self.path).query).get('id', [''])[0]
        from _mvqueue import turso_from_env
        j = read_job(turso_from_env(), jid) if jid else None
        send(self, 200 if j else 404, j or {'error': '找不到这个任务'})

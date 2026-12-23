"""GET /api/jobs — 自己的视频（最近 40 条）；POST {op: delete, id} — 从列表里删掉（只改状态，不动别人的、不动在跑的）；
POST {op: stop, id} — 停止正在处理的（见 _stop.py）。"""
import os, sys, time
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _http import send, body  # noqa: E402
from _auth import require  # noqa: E402

BUSY = ('plan_queued', 'planning', 'draw_queued', 'drawing', 'queued', 'claimed', 'running', 'redo_queued', 'redoing')


def list_jobs(db, n=40):
    from _mvqueue import job_row_to_dict
    rows, _ = db.q("SELECT id, created, updated, status, prompt, params, tasks, error FROM MyVideoJob WHERE status != 'deleted' ORDER BY created DESC LIMIT ?", [n])
    return [job_row_to_dict(r) for r in rows]


def delete_job(db, jid):
    rows, _ = db.q('SELECT status FROM MyVideoJob WHERE id=?', [str(jid or '')])
    if not rows:
        raise LookupError('找不到这个视频')
    if rows[0]['status'] in BUSY:
        raise PermissionError('这个视频还在处理，先点「停止」再删')
    _, n = db.q("UPDATE MyVideoJob SET status='deleted', updated=? WHERE id=? AND status=?", [time.time(), jid, rows[0]['status']])
    if n != 1:
        raise PermissionError('刚刚有变化，请刷新后再试')
    return {'id': jid, 'status': 'deleted'}


def handle_post(db, req):
    op = req.get('op')
    if op == 'delete':
        return delete_job(db, req.get('id'))
    if op == 'stop':
        from _stop import stop_job
        from _job import read_job
        stop_job(db, req.get('id'))
        return read_job(db, str(req.get('id')))
    raise ValueError('不支持的操作')


class handler(BaseHTTPRequestHandler):
    def _db(self, u):
        from _mvqueue import turso_from_env
        from _owner import Owned
        return Owned(turso_from_env(), u['id'])

    def do_GET(self):
        u = require(self, send)
        if u:
            send(self, 200, list_jobs(self._db(u)))

    def do_POST(self):
        u = require(self, send)
        if not u:
            return
        try:
            req = body(self, 4096)
            send(self, 200, handle_post(self._db(u), req))
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except PermissionError as e:
            send(self, 409, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            send(self, 400, {'error': str(e)})

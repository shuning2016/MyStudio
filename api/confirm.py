"""POST /api/confirm {id, choice} — 第二步：用户确认（可改写）分镜 → 生成任务进队列（status=queued），Mac 开始生成并扣费。
条件更新保证同一份分镜只能确认一次（防双击重复扣费）。"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import confirm_plan  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import allowed, configured, MAX_JOB_USD  # noqa: E402


def confirm(db, jid, choice, max_usd=MAX_JOB_USD):
    rows, _ = db.q('SELECT status, params FROM MyVideoJob WHERE id=?', [jid])
    if not rows:
        raise LookupError('找不到这个任务')
    if rows[0]['status'] != 'planned':
        raise PermissionError('这份分镜已经确认过或还没写好')
    params, tasks, total = confirm_plan(json.loads(rows[0]['params']), choice)
    if total > max_usd:
        raise ValueError(f'预估 ${total} 超过单次上限 ${max_usd}，请降低清晰度、时长或数量')
    _, n = db.q("UPDATE MyVideoJob SET status='queued', params=?, tasks=?, updated=? WHERE id=? AND status='planned'",
                [json.dumps(params, ensure_ascii=False), json.dumps(tasks, ensure_ascii=False), time.time(), jid])
    if n != 1:
        raise PermissionError('这份分镜已经确认过了')
    return {'id': jid, 'status': 'queued', 'params': params, 'tasks': tasks}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not configured():
            return send(self, 403, {'error': '云端还没配置队列'})
        if not allowed(self):
            return send(self, 401, {'error': '家庭口令不对'})
        try:
            req = body(self, 64 * 1024)
        except ValueError:
            return send(self, 413, {'error': '请求太大'})
        from _mvqueue import turso_from_env
        try:
            out = confirm(turso_from_env(), str(req.get('id') or ''), req.get('choice') or {})
        except LookupError as e:
            return send(self, 404, {'error': str(e)})
        except PermissionError as e:
            return send(self, 409, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            return send(self, 400, {'error': str(e)})
        send(self, 200, out)

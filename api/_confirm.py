"""POST /api/confirm {id, choice, op: confirm|quote|rewrite|hero, expect} — 第二步：用户确认（可改写）分镜 → 生成任务进队列（status=queued），Mac 开始生成并扣费。
条件更新保证同一份分镜只能确认一次（防双击重复扣费）。"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import confirm_plan, resolve_plan  # noqa: E402
import _hero  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import require, MAX_JOB_USD  # noqa: E402


def _load(db, jid):
    rows, _ = db.q('SELECT status, prompt, params FROM MyVideoJob WHERE id=?', [jid])
    if not rows:
        raise LookupError('找不到这个任务')
    if rows[0]['status'] != 'planned':
        raise PermissionError('这份分镜已经确认过或还没写好')
    return rows[0]['prompt'], json.loads(rows[0]['params'])


def _choice(choice, lib_db):
    """素材库里的音乐、skill：页面只传编号，这里核对存在并换成 {id, name}。"""
    choice = dict(choice or {})
    if choice.get('music_asset') or choice.get('skill_assets'):
        from _library import check_refs
        m, sk = check_refs(lib_db, [], choice.get('music_asset'), choice.get('skill_assets'))
        if 'music_asset' in choice:
            choice['music_asset'] = m
        if 'skill_assets' in choice:
            choice['skill_assets'] = sk
    return choice


def quote(db, jid, choice, max_usd=MAX_JOB_USD, lib_db=None):
    """按页面上最新的设置报价，不改任何东西。"""
    _, params = _load(db, jid)
    r = resolve_plan(params, _choice(choice, lib_db or db))
    return {k: r[k] for k in ('rec', 'plan', 'keys', 'missing', 'total', 'hero', 'music_usd', 'fill_usd', 'direct_usd', 'review_usd')} | {'max': max_usd}


def confirm(db, jid, choice, max_usd=MAX_JOB_USD, lib_db=None, expect=None):
    """expect：用户在确认框里看到的价格；和实际不一致就不提交。"""
    prompt, old = _load(db, jid)
    choice = _choice(choice, lib_db or db)
    if old.get('photos_expired'):
        raise ValueError('照片已过期，请重新添加照片并预览分镜')
    params, tasks, total = confirm_plan(old, choice)
    if total > max_usd:
        raise ValueError(f'预估 ${total} 超过单次上限 ${max_usd}，请降低清晰度、时长或数量')
    if expect is not None and abs(float(expect) - total) > 0.011:
        raise ValueError(f'价格有变化（现在是 ${total}），没有提交，请再确认一次')
    prompt = str(choice.get('prompt') or '').strip() or prompt
    _, n = db.q("UPDATE MyVideoJob SET status='queued', prompt=?, params=?, tasks=?, updated=?, error=NULL WHERE id=? AND status='planned'",
                [prompt, json.dumps(params, ensure_ascii=False), json.dumps(tasks, ensure_ascii=False), time.time(), jid])
    if n != 1:
        raise PermissionError('这份分镜已经确认过了')
    return {'id': jid, 'status': 'queued', 'prompt': prompt, 'params': params, 'tasks': tasks}


def rewrite(db, jid, choice, lib_db=None):
    """想法改了：按新想法重写分镜文字。沿用已经看过的照片描述，不重新看图、不用重传照片。"""
    prompt, old = _load(db, jid)
    choice = _choice(choice, lib_db or db)
    prompt = str(choice.get('prompt') or '').strip() or prompt
    r = resolve_plan(old, choice)
    params = dict(r['params'], rewrite=True, tools=choice['tools'] if isinstance(choice.get('tools'), list) else old.get('tools') or [])
    _, n = db.q("UPDATE MyVideoJob SET status='plan_queued', prompt=?, params=?, updated=?, error=NULL WHERE id=? AND status='planned'",
                [prompt, json.dumps(params, ensure_ascii=False), time.time(), jid])
    if n != 1:
        raise PermissionError('这份分镜已经确认过了')
    return {'id': jid, 'status': 'plan_queued', 'prompt': prompt, 'params': params, 'tasks': []}


def hero(db, jid, choice, req, lib_db=None):
    """照片里没有的主角：画定妆图、确认、画进照片（见 _hero.py）。页面上还没提交的分镜文字和设置一起存下来，画完回来不会丢。"""
    _, old = _load(db, jid)
    if old.get('photos_expired'):
        raise ValueError('照片已过期，请重新添加照片并预览分镜')
    r = resolve_plan(old, _choice(choice, lib_db or db))
    params = dict(r['params'], tools=choice['tools'] if isinstance(choice.get('tools'), list) else old.get('tools') or [])
    draw = _hero.request(params['storyboard'], r['plan'], req)
    new = 'draw_queued' if draw else 'planned'
    _, n = db.q("UPDATE MyVideoJob SET status=?, params=?, updated=?, error=NULL WHERE id=? AND status='planned'",
                [new, json.dumps(params, ensure_ascii=False), time.time(), jid])
    if n != 1:
        raise PermissionError('这份分镜刚刚有变化，请刷新后再试')
    from _job import read_job
    return read_job(db, jid)


def handle(db, req, max_usd=MAX_JOB_USD, lib_db=None):
    jid, choice, op = str(req.get('id') or ''), req.get('choice') or {}, req.get('op') or 'confirm'
    if op == 'quote':
        return quote(db, jid, choice, max_usd, lib_db)
    if op == 'rewrite':
        return rewrite(db, jid, choice, lib_db)
    if op == 'hero':
        return hero(db, jid, choice, req, lib_db)
    if op != 'confirm':
        raise ValueError('不支持的操作')
    return confirm(db, jid, choice, max_usd, lib_db, req.get('expect'))


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        u = require(self, send)
        if not u:
            return
        try:
            req = body(self, 64 * 1024)
        except ValueError:
            return send(self, 413, {'error': '请求太大'})
        from _mvqueue import turso_from_env
        try:
            from _owner import Owned
            db = Owned(turso_from_env(), u['id'])
            out = handle(db, req, MAX_JOB_USD, db)
        except LookupError as e:
            return send(self, 404, {'error': str(e)})
        except PermissionError as e:
            return send(self, 409, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            return send(self, 400, {'error': str(e)})
        send(self, 200, out)

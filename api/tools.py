"""GET /api/tools — relay=可排队交给 Mac 生成；preview=只能预览；login=要先登录 fuofuo.com。附带当前用户、Mac 是否在线。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import TOOLS  # noqa: E402
from _http import send  # noqa: E402
from _auth import configured, user_of, has_full_access, LOGIN_URL, MAX_JOB_USD, WORKER_STALE_S  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        out = {'mode': 'relay' if configured() else 'preview', 'tools': TOOLS, 'max': MAX_JOB_USD}
        if configured():
            try:
                u = user_of(self.headers.get('Cookie', ''))
            except Exception:
                # 核对不了不等于没登录：别把人送去重新输密码，让页面过一会儿自己重试
                return send(self, 503, {'error': '暂时连不上 fuofuo.com 核对登录，请稍后再试'})
            if not u or not has_full_access(u['role']):
                out.update(mode='login', login=LOGIN_URL, denied=bool(u))
                return send(self, 200, out)
            out['user'] = dict(name=u['name'], username=u['username'])
            from _mvqueue import turso_from_env, worker_age
            try:
                age = worker_age(turso_from_env())
                out['worker_online'] = age is not None and age < WORKER_STALE_S
                out['worker_age'] = None if age is None else round(age)
            except Exception:
                out['worker_online'] = None
        send(self, 200, out)

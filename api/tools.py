"""GET /api/tools — relay=可排队交给 Mac 生成；preview=只能预览。附带 Mac 是否在线。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import TOOLS  # noqa: E402
from _http import send  # noqa: E402
from _auth import configured, MAX_JOB_USD, WORKER_STALE_S  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        out = {'mode': 'relay' if configured() else 'preview', 'tools': TOOLS, 'max': MAX_JOB_USD}
        if configured():
            from _mvqueue import turso_from_env, worker_age
            try:
                age = worker_age(turso_from_env())
                out['worker_online'] = age is not None and age < WORKER_STALE_S
                out['worker_age'] = None if age is None else round(age)
            except Exception:
                out['worker_online'] = None
        send(self, 200, out)

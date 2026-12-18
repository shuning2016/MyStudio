"""GET /api/health — 需登录：队列是否配置、Mac 心跳多久前。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _http import send  # noqa: E402
from _auth import require  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not require(self, send):
            return
        from _mvqueue import turso_from_env, worker_age
        age = worker_age(turso_from_env())
        send(self, 200, {'configured': True, 'worker_age_s': None if age is None else round(age)})

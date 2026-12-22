"""POST /api/estimate — 与本机服务器同一套预估逻辑。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import estimate  # noqa: E402
from _http import send, body  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            send(self, 200, estimate(body(self)))
        except (ValueError, KeyError, TypeError) as e:
            send(self, 400, {'error': str(e)})

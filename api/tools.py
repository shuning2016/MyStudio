"""GET /api/tools — 在线预览模式：只给工具能力，不能生成。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import TOOLS  # noqa: E402
from _http import send  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        send(self, 200, {'mode': 'preview', 'tools': TOOLS})

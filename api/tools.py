"""GET /api/tools — 云端已配置 Compass 时为 cloud 模式（需口令才能生成），否则只能预览。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import TOOLS  # noqa: E402
from _http import send  # noqa: E402
from _auth import configured, MAX_JOB_USD  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        send(self, 200, {'mode': 'cloud' if configured() else 'preview', 'tools': TOOLS, 'max': MAX_JOB_USD})

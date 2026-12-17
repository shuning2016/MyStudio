"""GET /api/jobs — 在线预览没有生成记录。"""
from http.server import BaseHTTPRequestHandler
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
from _http import send  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        send(self, 200, [])

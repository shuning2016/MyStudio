"""POST /api/generate — 在线预览不生成：Compass 密钥只留在本机。"""
from http.server import BaseHTTPRequestHandler
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
from _http import send  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        send(self, 403, {'error': '在线预览不能生成视频：请在本机运行 python3 server.py 后打开 http://127.0.0.1:8790/'})

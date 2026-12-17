"""GET /api/health — 需口令。检查 Vercel 能否连到 Compass（只读，不建任务）；?url= 可顺便测一个结果链接能否访问。"""
import os, sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import requests
sys.path.insert(0, os.path.dirname(__file__))
from _http import send  # noqa: E402
from _auth import allowed, configured, BASE, TOKEN  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not allowed(self):
            return send(self, 401, {'configured': configured(), 'error': '需要口令'})
        out = {}
        try:
            r = requests.get(BASE + '/models', headers={'Authorization': 'Bearer ' + TOKEN}, timeout=20)
            out['compass'] = r.status_code
            out['models'] = len(r.json().get('data', [])) if r.status_code == 200 else r.text[:200]
        except Exception as e:
            out['compass'] = f'{type(e).__name__}: {e}'[:200]
        qs = parse_qs(urlparse(self.path).query)
        if qs.get('probe'):   # 必然失败的提交（比例非法）：400=请求到了 Compass，403=被网关拦截；不会建任务
            try:
                r = requests.post(BASE + '/contents/generations/tasks', headers={'Authorization': 'Bearer ' + TOKEN}, timeout=20,
                                  json={'model': 'dreamina-seedance-2-5-260628', 'content': [{'type': 'text', 'text': 'x'}],
                                        'resolution': '720p', 'duration': 5, 'ratio': 'zz'})
                out['submit_probe'] = r.status_code
            except Exception as e:
                out['submit_probe'] = type(e).__name__
            try:
                out['egress_ip'] = requests.get('https://api.ipify.org', timeout=10).text
            except Exception:
                pass
        u = qs.get('url', [''])[0]
        if u:
            try:
                out['url'] = requests.get(u, headers={'Range': 'bytes=0-15'}, timeout=20).status_code
            except Exception as e:
                out['url'] = f'{type(e).__name__}'
        send(self, 200, out)

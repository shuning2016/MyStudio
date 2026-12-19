"""Vercel Python 函数的小工具：读 JSON、回 JSON。"""
import json


def send(h, code, obj, headers=()):
    b = json.dumps(obj, ensure_ascii=False).encode()
    h.send_response(code)
    h.send_header('Content-Type', 'application/json; charset=utf-8')
    h.send_header('Cache-Control', 'no-store')
    h.send_header('Content-Length', str(len(b)))
    for k, v in headers:
        h.send_header(k, v)
    h.end_headers()
    h.wfile.write(b)


def body(h, limit=1 << 20):
    n = int(h.headers.get('Content-Length') or 0)
    if n > limit:
        raise ValueError('请求太大')
    return json.loads(h.rfile.read(n) or b'{}')

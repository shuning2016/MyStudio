"""一个 Vercel 函数里放同一类的几个接口（Hobby 版最多 12 个函数；2026-12-22 由 12 个合到 8 个，只合并同一类的）。
网址不变：vercel.json 把 /api/plan 这类网址转发到合并后的函数，并带上 ?route=plan；这里按 route（没有就看路径最后一段）
交给原来的处理代码（各模块里的 handler 类），原来的处理代码一行不改。"""
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from _http import send


def dispatcher(routes):
    """routes：{'plan': _plan.handler, ...}，返回一个 Vercel 能用的 handler 类。"""
    class handler(BaseHTTPRequestHandler):
        def _go(self, method):
            u = urlparse(self.path)
            name = parse_qs(u.query).get('route', [''])[0] or u.path.rstrip('/').rsplit('/', 1)[-1]
            target = routes.get(name)
            if target is None:
                return send(self, 404, {'error': 'unknown endpoint'})
            fn = getattr(target, method, None)
            if fn is None:
                return send(self, 405, {'error': 'method not allowed'})
            self.__class__ = target   # 之后这次请求完全由原来的处理代码负责
            return fn(self)

        def do_GET(self):
            return self._go('do_GET')

        def do_POST(self):
            return self._go('do_POST')
    return handler

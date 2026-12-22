"""Vercel 函数合并（12 → 8）：每个网址都有去处、函数不超上限、转发到对的处理代码。不联网。
运行：python3 tests/route_test.py"""
import io, json, os, re, sys
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api')]
import _plan, _confirm, _job, _jobs, _tools, _estimate, _route   # noqa: E402
import order, tasks, info                                         # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)


api = Path(ROOT) / 'api'
funcs = sorted(p.stem for p in api.glob('*.py') if not p.name.startswith('_'))
check('Vercel 函数 8 个（Hobby 上限 12）', funcs == ['anime', 'info', 'lessons', 'library', 'museapp', 'order', 'redo', 'tasks'], funcs)
vj = json.load(open(Path(ROOT) / 'vercel.json'))
check('vercel.json 里配置的函数文件都存在', all((Path(ROOT) / k).exists() for k in vj['functions']), list(vj['functions']))
check('运行时间上限：下单 30 秒、任务查询 15 秒、页面信息 15 秒', vj['functions']['api/order.py']['maxDuration'] == 30
      and vj['functions']['api/tasks.py']['maxDuration'] == 15 and vj['functions']['api/info.py']['maxDuration'] == 15)
rw = {r['source']: r['destination'] for r in vj['rewrites']}
want = {'/api/plan': ('order', 'plan'), '/api/confirm': ('order', 'confirm'), '/api/job': ('tasks', 'job'), '/api/jobs': ('tasks', 'jobs'),
        '/api/tools': ('info', 'tools'), '/api/estimate': ('info', 'estimate')}
check('六个旧网址都转发到合并后的函数，并带上 route', all(rw.get(s) == f'/api/{f}?route={r}' for s, (f, r) in want.items()), rw)
# 页面、脚本里用到的每个 /api/xxx 都有去处（函数文件或转发）
used = set()
for f in list(Path(ROOT).glob('*.html')) + list(Path(ROOT).glob('*.js')):
    used |= set(re.findall(r'(?<![\w.])/api/([a-z]+)', f.read_text(encoding='utf-8')))   # 不算 https://fuofuo.com/api/... 这种别的站
dead = sorted(u for u in used if u not in funcs and f'/api/{u}' not in rw)
check('页面用到的接口都有去处（没有 404）', not dead, dead)
check('generate 网页入口已删、页面不再用', 'generate' not in funcs and 'generate' not in used)


class Fake:
    """模拟一次请求：只看分发到了哪个处理代码。"""
    def __init__(self, cls, path, method):
        self.hit = None
        h = cls.__new__(cls); h.path = path; h.headers = {}; h.wfile = io.BytesIO(); h.rfile = io.BytesIO()
        h.send_response = lambda c, *a: setattr(self, 'code', c); h.send_header = lambda *a: None; h.end_headers = lambda: None
        self.h = h; self.method = method


def route_of(entry, path, method='GET'):
    seen = []
    targets = {'order': (_plan, _confirm), 'tasks': (_job, _jobs), 'info': (_tools, _estimate)}[entry.__name__]
    saved = {}
    for m in targets:
        for meth in ('do_GET', 'do_POST'):
            if hasattr(m.handler, meth):
                saved[(m, meth)] = getattr(m.handler, meth)
                setattr(m.handler, meth, (lambda mod: (lambda self: seen.append(mod.__name__)))(m))
    try:
        f = Fake(entry.handler, path, method); getattr(f.h, 'do_' + method)()
        return seen[0] if seen else getattr(f, 'code', None)
    finally:
        for (m, meth), fn in saved.items():
            setattr(m.handler, meth, fn)


check('下单：route=plan → _plan、route=confirm → _confirm', route_of(order, '/api/order?route=plan', 'POST') == '_plan' and route_of(order, '/api/order?route=confirm', 'POST') == '_confirm')
check('任务查询：保留原来的 id 参数', route_of(tasks, '/api/tasks?route=job&id=20261222-x') == '_job' and route_of(tasks, '/api/tasks?route=jobs') == '_jobs')
check('页面信息：tools / estimate', route_of(info, '/api/info?route=tools') == '_tools' and route_of(info, '/api/info?route=estimate', 'POST') == '_estimate')
check('没带 route 时按原路径最后一段分发（Vercel 若保留原网址也能用）', route_of(tasks, '/api/job?id=1') == '_job' and route_of(order, '/api/plan', 'POST') == '_plan')
check('不认识的接口：404', route_of(order, '/api/order?route=jobs', 'POST') == 404)
check('方法不对：405（plan 只收 POST）', route_of(order, '/api/order?route=plan', 'GET') == 405)

print('全部通过' if ok else '有失败')
sys.exit(0 if ok else 1)

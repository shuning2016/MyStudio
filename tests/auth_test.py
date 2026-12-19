"""fuofuo 登录 + 每人一套数据 + 制作流程（定稿 / 继续修改 / 已保存 / 轮次）。不联网、不花钱。
运行：python3 tests/auth_test.py"""
import json, os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ.update(TURSO_DATABASE_URL='x', TURSO_AUTH_TOKEN='x', R2_ACCOUNT_ID='a', R2_ACCESS_KEY_ID='k', R2_SECRET_ACCESS_KEY='s', R2_BUCKET='b', R2_PUBLIC_URL='https://pub-x.r2.dev')
import _auth, _redo, _core                       # noqa: E402
import _library as lib                           # noqa: E402
import _login, _mvqueue                          # noqa: E402
from _mvqueue import LocalDB                     # noqa: E402
from _owner import Owned, migrate                # noqa: E402
from job import read_job                         # noqa: E402
from jobs import list_jobs, delete_job           # noqa: E402
from plan import new_plan_job                    # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)


def err(fn):
    try:
        fn(); return ''
    except Exception as e:
        return f'{type(e).__name__}: {e}'


LOGIN_DB = LocalDB(':memory:'); _mvqueue.turso_from_env = lambda *a: LOGIN_DB

# 1 登录
C = '__Secure-authjs.session-token'
check('只转发 fuofuo 的登录 cookie（含分块），别的不转发', _auth.session_cookies(f'a=1; {C}.1=Y; {C}.0=X; other=2') == f'{C}.0=X; {C}.1=Y'
      and _auth.session_cookies('a=1; authjs.session-tokenX=9') == '')
asked = []
def ask(c):
    asked.append(c)
    return {'tok-shun': {'id': 'U1', 'username': 'shuning', 'name': 'Shuning', 'role': 'admin'},
            'tok-ke': {'id': 'U2', 'username': 'wangke', 'name': 'Ke', 'role': 'member'},
            'tok-dad': {'id': 'U9', 'username': 'w', 'name': 'W', 'role': 'health'}}.get(c.split('=', 1)[1])
u = _auth.user_of(f'{C}=tok-shun', ask)
check('登录了：拿到 fuofuo 账号', u == {'id': 'U1', 'username': 'shuning', 'name': 'Shuning', 'role': 'admin'}, u)
_auth.user_of(f'{C}=tok-shun', ask)
check('60 秒内不重复问 fuofuo', len(asked) == 1)
check('没登录 / 登录过期：None', _auth.user_of('', ask) is None and _auth.user_of(f'{C}=bad', ask) is None)
check('只有家人能用：health 账号拒绝', not _auth.has_full_access('health') and _auth.has_full_access('member') and _auth.has_full_access(None))


class H:
    def __init__(self, cookie): self.headers = {'Cookie': cookie}
sent = []
real = _auth._ask; _auth._ask = ask; _auth._cache.clear()
try:
    r1 = _auth.require(H(''), lambda h, c, b: sent.append((c, b)))
    r2 = _auth.require(H(f'{C}=tok-dad'), lambda h, c, b: sent.append((c, b)))
    r3 = _auth.require(H(f'{C}=tok-ke'), lambda h, c, b: sent.append((c, b)))
finally:
    _auth._ask = real
check('没登录 → 401，并告诉页面去哪登录', r1 is None and sent[0][0] == 401 and sent[0][1]['login'] == 'https://fuofuo.com/login')
check('不是家人 → 403', r2 is None and sent[1][0] == 403)
check('家人 → 通过', r3 and r3['id'] == 'U2' and len(sent) == 2)

# 1b 核对登录出错 ≠ 没登录：重试，还不行就 503（页面会自己重试），不送去重新输密码
import requests as _rq, tools as _tools          # noqa: E402
class _R:
    def __init__(self, code, body=None): self.status_code, self._b = code, body
    def json(self): return self._b
seq = []
real_get, real_sleep = _rq.get, _auth.time.sleep
def fake_get(url, headers=None, timeout=None):
    r = seq.pop(0)
    if isinstance(r, Exception): raise r
    return r
_rq.get, _auth.time.sleep = fake_get, (lambda s: None)
try:
    seq[:] = [_rq.ConnectionError('x'), _R(502), _R(200, {'user': {'id': 'U1', 'role': 'admin'}})]
    got = _auth._ask(f'{C}=tok')
    check('fuofuo 偶尔连不上 / 502：自动重试后认出本人', got and got['id'] == 'U1' and seq == [])
    seq[:] = [_rq.Timeout('x')] * 3
    check('连试 3 次都不行才报错', 'Timeout' in err(lambda: _auth._ask(f'{C}=tok')) and seq == [])
    seq[:] = [_R(200, {})]
    check('fuofuo 明确说没登录：None（这时才该去登录）', _auth._ask(f'{C}=tok') is None)

    class TH(_tools.handler):
        def __init__(self, cookie): self.headers = {'Cookie': cookie}
    out = []
    real_send, real_user_of = _tools.send, _auth.user_of
    _tools.send = lambda h, code, body, headers=(): out.append((code, body))
    try:
        _auth.user_of = lambda c, a=None: (_ for _ in ()).throw(RuntimeError('down'))
        TH(f'{C}=tok').do_GET()
        check('/api/tools 核对出错 → 503，不返回 login（页面不会跳去输密码）', out[-1][0] == 503 and out[-1][1].get('mode') != 'login')
        _auth.user_of = lambda c, a=None: None
        TH('').do_GET()
        check('/api/tools 真没登录 → mode=login', out[-1][0] == 200 and out[-1][1]['mode'] == 'login' and not out[-1][1]['denied'])
    finally:
        _tools.send, _auth.user_of = real_send, real_user_of
finally:
    _rq.get, _auth.time.sleep = real_get, real_sleep

# 1c MyStudio 自己记住登录：fuofuo 的 cookie 丢了也不用再输密码
UA = 'Mozilla/5.0 (Linux; Android 10; K) Chrome/159'
ldb = LocalDB(':memory:'); SHUN, KE, DAD = (f'{C}=tok-{x}' for x in ('shun', 'ke', 'dad'))
def op(cookie, ask=ask, db=ldb): _auth._cache.clear(); _login._cache.clear(); return _auth.open_page(cookie, db, UA, ask)
def down(c): raise RuntimeError('fuofuo down')
def jar(heads): return heads[0][1].split(';')[0]
count = lambda t: ldb.q(f'SELECT COUNT(*) n FROM {t}')[0][0]['n']
logs = lambda: [r['info'] for r in ldb.q('SELECT info FROM MyVideoLoginLog ORDER BY at')[0]]
u, hs = op(SHUN); mine = jar(hs); attrs = hs[0][1]
check('fuofuo 认出后发自己的登录：只给本站、脚本读不到、存 400 天', u['id'] == 'U1' and mine.startswith('__Host-mystudio-login=') and all(x in attrs for x in ('Path=/', 'HttpOnly', 'Secure', 'SameSite=Lax', 'Max-Age=34560000')) and 'Domain' not in attrs, attrs)
check('库里只存哈希，不存能直接用的登录', mine.split('=', 1)[1] not in str(ldb.q('SELECT * FROM MyVideoLogin')[0]) and count('MyVideoLogin') == 1)
u, hs = op(mine)
check('fuofuo 的 cookie 丢了：照样进，续期，并记下一笔', u['id'] == 'U1' and jar(hs) == mine and count('MyVideoLogin') == 1 and '登录丢了' in logs()[-1] and 'fuofuo cookie 没有' in logs()[-1], logs())
check('fuofuo 说 cookie 无效 / 连不上：照样进', op(f'{C}=bad; {mine}')[0]['id'] == 'U1' and op(f'{SHUN}; {mine}', down)[0]['id'] == 'U1')
n = []; _auth.who(mine, ldb, lambda c: n.append(c)); check('平时的接口认自己的登录，不再去问 fuofuo', _auth.who(f'{SHUN}; {mine}', ldb, lambda c: n.append(c))['id'] == 'U1' and n == [])
u, hs = op(f'{SHUN}; {mine}'); check('两份都在：沿用同一份，不越发越多', jar(hs) == mine and count('MyVideoLogin') == 1)
u, hs = op(f'{KE}; {mine}'); kes = jar(hs)
check('同一台设备换人登录 fuofuo：跟着换，旧的作废', u['id'] == 'U2' and kes != mine and op(mine)[0] is None and op(kes)[0]['id'] == 'U2')
u, hs = op(f'fuofuo_out=1; {kes}')
check('在 fuofuo 点了退出：一起退出，清掉 cookie', u is None and 'Max-Age=0' in hs[0][1] and count('MyVideoLogin') == 0 and op(kes)[0] is None)
mine = jar(op(SHUN)[1]); _auth._cache.clear(); _login._cache.clear()
check('退出记号在、接口也立刻不认；重新登录 fuofuo 就又认', _auth.who(f'fuofuo_out=1; {mine}', ldb, ask) is None and _auth.who(f'fuofuo_out=1; {SHUN}; {mine}', ldb, ask)['id'] == 'U1')
check('退出记号在、但 fuofuo 正好连不上：不误删登录', op(f'fuofuo_out=1; {SHUN}; {mine}', down)[0]['id'] == 'U1' and op(mine)[0]['id'] == 'U1')
u, hs = op(f'{DAD}; {mine}'); check('换成不是家人的账号：不给用，旧登录作废', u['role'] == 'health' and op(mine)[0] is None)
check('乱写、伪造的 cookie 不认', all(op(f'__Host-mystudio-login={x}')[0] is None for x in ('', 'x', 'A' * 43, "' OR 1=1 --")))
mine = jar(op(SHUN)[1]); ldb.q('UPDATE MyVideoLogin SET seen=?', [time.time() - 399 * 86400]); a = op(mine)[0]
fresh = float(ldb.q('SELECT seen FROM MyVideoLogin')[0][0]['seen']); ldb.q('UPDATE MyVideoLogin SET seen=?', [time.time() - 401 * 86400])
check('399 天没用仍认得并续期；401 天才过期', a and time.time() - fresh < 5 and op(mine)[0] is None)
class Bad:
    def q(self, *a): raise RuntimeError('db down')
check('库连不上：有 fuofuo 登录照常进；只有自己的登录就报错重试，不送去输密码', op(SHUN, ask, Bad())[0]['id'] == 'U1' and 'db down' in err(lambda: op(mine, ask, Bad())) and 'db down' in err(lambda: _auth.who(mine, Bad(), ask)))
check('两份都没有 → 去登录，并记下缺了什么', op('')[0] is None and '要重新登录' in logs()[-1])
k = len(logs()); _auth.open_page('', ldb, 'curl/8', ask); check('爬虫、脚本不记', len(logs()) == k)

# 1d 旧网址收不到 fuofuo 的登录（cookie 只发给 *.fuofuo.com）：打开页面一律转到新网址
rd = json.load(open(os.path.join(ROOT, 'vercel.json')))['redirects']
check('旧网址的首页和三个页面都转到 myvideo.fuofuo.com，只针对旧网址', len(rd) == 2 and all(r['destination'].startswith('https://myvideo.fuofuo.com/') and r['has'] == [{'type': 'host', 'value': 'mystudio-taupe.vercel.app'}] and not r['permanent'] for r in rd)
      and all(p in rd[1]['source'] for p in ('simple', 'studio', 'library')))

# 2 每人一套数据
db = LocalDB(':memory:'); A, B = Owned(db, 'U1'), Owned(db, 'U2')
class Blob:
    def put(self, *a, **k): return 'local:x'
ja = new_plan_job({'prompt': '珂的视频', 'duration': 10}, A, Blob()); jb = new_plan_job({'prompt': '珈的视频', 'duration': 10}, B, Blob())
check('新任务默认 480p', ja['params']['resolution'] == '480p')
check('各看各的视频列表', [x['prompt'] for x in list_jobs(A)] == ['珂的视频'] and [x['prompt'] for x in list_jobs(B)] == ['珈的视频'])
check('看不到、改不了别人的视频', read_job(B, ja['id']) is None and 'LookupError' in err(lambda: _redo.request(B, ja['id'], {'op': 'finalize', 'n': 0}, 30, read_job))
      and 'LookupError' in err(lambda: delete_job(B, ja['id'])))
check('还在处理的不能删', 'PermissionError' in err(lambda: delete_job(A, ja['id'])))
db.q("UPDATE MyVideoJob SET status='done' WHERE id=?", [ja['id']])
delete_job(A, ja['id'])
check('删掉后从列表消失，别人的不受影响', list_jobs(A) == [] and len(list_jobs(B)) == 1 and db.q('SELECT status FROM MyVideoJob WHERE id=?', [ja['id']])[0][0]['status'] == 'deleted')
fa = lib.add_folder(A, '旅行'); sa = lib.add_text(A, 'skill', '我的镜头', 'TEXT'); lib.add_text(B, 'prompt', '珈的提示词', 'x')
check('素材库各管各的', [f['name'] for f in lib.folders(B)] == [] and [a['name'] for a in lib.list_assets(B)['assets']] == ['珈的提示词'])
check('不能删、改、用别人的素材', 'LookupError' in err(lambda: lib.trash_asset(B, sa['id'])) and 'LookupError' in err(lambda: lib.edit_folder(B, fa['id'], '偷改'))
      and 'LookupError' in err(lambda: new_plan_job({'prompt': 'x', 'skill_assets': [sa['id']]}, B, Blob(), lib_db=B)))
check('自己的素材可以用', new_plan_job({'prompt': 'x', 'skill_assets': [sa['id']]}, A, Blob(), lib_db=A)['params']['skill_assets'][0]['name'] == '我的镜头')
migrate(db, 'U1')
check('迁移可以重复跑，旧数据归给 Shuning', db.q('SELECT COUNT(*) n FROM MyVideoAsset WHERE owner IS NULL', [])[0][0]['n'] == 0)
check('联表 / 子查询直接拒绝（防止绕过）', 'PermissionError' in err(lambda: A.q('SELECT * FROM MyVideoJob WHERE id IN (SELECT id FROM MyVideoJob)')))

# 3 默认 480p 时的推荐
P = [{'people': False}]
check('没有真人：480p 推荐 Seedance，1080p 推荐 Veo；有真人一律可灵', _core.recommend_tool(P, '480p')[0] == 'seedance' and _core.recommend_tool(P, '1080p')[0] == 'veo'
      and _core.recommend_tool([{'people': True}], '480p')[0] == 'kling')
sb = dict(photos=P * 2, tool='veo', reason='旧', beats={'0-1': 'x'})
r = _core.resolve_plan(dict(storyboard=sb, n_images=2, duration=10, resolution='1080p'), {'tools': [], 'resolution': '480p'})
check('看完图后改成 480p：推荐跟着变成 Seedance，并说明原因', r['plan'][0]['tool'] == 'seedance' and r['rec'][0] == 'seedance' and '480p' in r['rec'][1])

# 4 制作流程：定稿 / 继续修改 / 已保存
t = dict(tool='seedance', name='Seedance 2.5', n=1, status='done', resolution='480p', video='v', segs=[dict(i=0, first=0, last=None, duration=5, status='done', local='/x')])
db.q("UPDATE MyVideoJob SET status='done', tasks=? WHERE id=?", [json.dumps([t]), jb['id']])
R = lambda **k: _redo.request(B, jb['id'], dict(n=0, **k), 30, read_job)
t2 = R(op='finalize')['tasks'][0]
check('定稿', t2.get('final'))
check('定稿后不能再重做、换版本、改提示词', all('继续修改' in err(lambda op=op: R(op=op, seg=0, mode='seedance', note='x', take=0)) for op in ('redo', 'prompts', 'pick')))
check('定稿后可以变清晰', [o['k'] for o in R(op='hd_quote')['options']][:2] == ['up-pro', 'up-std'])
check('保存：记下来；高清版编号不对就拒绝', R(op='saved')['tasks'][0]['saved']['hd'] is None and 'ValueError' in err(lambda: R(op='saved', hd=3)))
check('继续修改：解除定稿', not R(op='reopen')['tasks'][0].get('final'))
j = read_job(B, jb['id']); j['tasks'][0]['fix'] = dict(status='ready', items=[])
db.q('UPDATE MyVideoJob SET tasks=? WHERE id=?', [json.dumps(j['tasks']), jb['id']])
check('有写好没用的新提示词时，先处理再定稿', '新提示词' in err(lambda: R(op='finalize')))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

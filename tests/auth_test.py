"""fuofuo 登录 + 每人一套数据 + 制作流程（定稿 / 继续修改 / 已保存 / 轮次）。不联网、不花钱。
运行：python3 tests/auth_test.py"""
import json, os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ.update(TURSO_DATABASE_URL='x', TURSO_AUTH_TOKEN='x', BLOB_READ_WRITE_TOKEN='vercel_blob_rw_store_x')
import _auth, _redo, _core                       # noqa: E402
import _library as lib                           # noqa: E402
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
    real_send, real_user_of = _tools.send, _tools.user_of
    _tools.send = lambda h, code, body: out.append((code, body))
    try:
        _tools.user_of = lambda c: (_ for _ in ()).throw(RuntimeError('down'))
        TH(f'{C}=tok').do_GET()
        check('/api/tools 核对出错 → 503，不返回 login（页面不会跳去输密码）', out[-1][0] == 503 and out[-1][1].get('mode') != 'login')
        _tools.user_of = lambda c: None
        TH('').do_GET()
        check('/api/tools 真没登录 → mode=login', out[-1][0] == 200 and out[-1][1]['mode'] == 'login' and not out[-1][1]['denied'])
    finally:
        _tools.send, _tools.user_of = real_send, real_user_of
finally:
    _rq.get, _auth.time.sleep = real_get, real_sleep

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

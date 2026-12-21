"""自己的 Muse 账号（museapp）：Mac 记交接、Muse 取活交回、Mac 下载拼片。假存储、假 Muse，不花钱、不联网。
运行：python3 tests/museapp_test.py"""
import os, sys, tempfile, time, types
from pathlib import Path
from unittest import mock
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _core, _redo, _museapp as M, skillbook, animator   # noqa: E402
from _mvqueue import LocalDB, worker_note, check_tables   # noqa: E402
from pipeline import Pipeline, seg_timeout                 # noqa: E402

pt = types.SimpleNamespace(); _src = (Path(ROOT) / 'tests' / 'pipeline_test.py').read_text(encoding='utf-8').split('# 1 规划')[0]
_ns = {'__file__': __file__}; exec(_src, _ns); pt.__dict__.update(_ns)

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)


class FakeR2:
    host = 'acct.r2.cloudflarestorage.com'; bucket = 'mystudio'; key_id = 'KID'; secret = 'SECRET'; public = 'https://pub.example'
    def __init__(self): self.files = {}
    def put(self, pathname, data, ct, ttl_days=None):
        u = f'{self.public}/misc/{len(self.files)}-{Path(pathname).name}'; self.files[u] = data; return u
    def delete(self, urls): pass


# 1 规划、报价、提示词写法
p = _core.plan(dict(tools=['museapp', 'muse'], image_count=3, resolution='1080p', duration=15, ratio='adaptive', sound='music'))
mine, comp = p
check('Muse 账号：视频不花钱，720p，分段和 Compass 的 Muse 一样', mine['usd'] == 0 and mine['resolution'] == '720p' and
      [(s['first'], s['duration']) for s in mine['segs']] == [(s['first'], s['duration']) for s in comp['segs']], (mine['usd'], mine['segs']))
check('报价说明写清楚：用账号额度、要等 Muse 来取', any('每周额度' in n for n in mine['notes']), mine['notes'])
check('提示词按 Muse Video 2 写（字数、写法、老毛病）', skillbook.MODEL_NOTE['museapp'] == skillbook.MODEL_NOTE['muse'] and skillbook.BUDGET['museapp'] == 6000
      and animator.HABITS['museapp'] == animator.HABITS['muse'] and _redo.PROMPT_MAX['museapp'] >= skillbook.BUDGET['museapp'] + skillbook.REVISE_SLACK)
check('不锁结尾画面（Muse 只收首帧）', not _core.locks_end('museapp'))
check('重做也能选 Muse 账号', _redo.MODES['museapp']['tool'] == 'museapp')
check('一段最多等两天多（Compass 的还是 90 分钟）', seg_timeout('museapp') > 48 * 3600 and seg_timeout('kling') == 90 * 60)
check('交接表在允许名单里', check_tables('SELECT id FROM MyVideoMuse') is None)

# 2 交接：Mac 记一行 → Muse 取 → 传文件 → 交回 → Mac 拿到链接
db = LocalDB(':memory:'); r2 = FakeR2(); br = M.Bridge(db, r2, crop=lambda d, r: d)
rid, err, ratio = br.submit('b', 't', dict(tool='museapp', name='Muse 我的账号', seg=1, duration=5, ratio='16:9'), 'A girl waves.', '16:9', [b'JPEG'])
check('提交：给一个交接号，首帧图传到公网', rid and rid.startswith('mu-') and not err and ratio == '16:9' and len(r2.files) == 1, (rid, err))
check('还没人取：在跑', br.check('b', 't', 'museapp', rid)['status'] == 'running')
nx = M.next_job(db, r2)
j = nx['job']
check('Muse 取到：提示词、首帧、秒数、画幅、上传地址都有', j and j['id'] == rid and j['prompt'] == 'A girl waves.' and j['duration'] == 5 and j['aspect_ratio'] == '16:9'
      and j['image_url'] in r2.files and 'X-Amz-Signature=' in j['upload_url'] and 'X-Amz-Expires=259200' in j['upload_url'] and 'instructions' in nx, nx)
check('同一条不会被取两次', M.next_job(db, r2)['job'] is None)
check('记下 Muse 来过', M.last_seen(db) is not None and M.last_seen(db) < 5)
with mock.patch('requests.head', return_value=types.SimpleNamespace(status_code=404)):
    try:
        M.finish(db, dict(op='done', id=rid), r2); check('没传文件就说做完：拒绝', False)
    except ValueError as e:
        check('没传文件就说做完：拒绝并说明', 'upload_url' in str(e))
with mock.patch('requests.head', return_value=types.SimpleNamespace(status_code=200)):
    M.finish(db, dict(op='done', id=rid), r2)
r = br.check('b', 't', 'museapp', rid)
check('交回后：Mac 拿到 R2 上的成片地址、花费 0', r['status'] == 'done' and r['video_url'].startswith('https://pub.example/ref/muse-out-' + rid) and r['usd'] == 0, r)
try:
    M.finish(db, dict(op='done', id=rid), r2); check('重复交回：拒绝', False)
except LookupError:
    check('重复交回：拒绝', True)

# 3 失败、放回、过期、坏输入
rid2, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='9:16'), 'P', '9:16', [])
check('没有照片：文生视频，不传图', M.next_job(db, r2)['job']['image_url'] is None)
M.finish(db, dict(op='fail', id=rid2, error='Video 2 not available'))
r = br.check('b', 't', 'museapp', rid2)
check('Muse 说做不了：这一段失败并带原因', r['status'] == 'failed' and 'Video 2 not available' in r['error'], r)
rid3, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
M.next_job(db, r2)
j = M.next_job(db, r2, now=time.time() + M.RECLAIM_S + 60)['job']
check('取走两小时没交：放回去重新给', j and j['id'] == rid3)
for k in range(6):
    M.next_job(db, r2, now=time.time() + (k + 2) * (M.RECLAIM_S + 60))
check('取走几次都没交：也不判失败，一直排着', br.check('b', 't', 'museapp', rid3)['status'] == 'running')
rid4, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
with mock.patch('_museapp.time.time', return_value=time.time() + 30 * 86400):
    r = br.check('b', 't', 'museapp', rid4)
check('等多久都不判失败（Shuning：不许卡住、不许切别的模型）', r['status'] == 'running', r)
# 额度用完：放回去，到点再给
db.q("UPDATE MyVideoMuse SET status='done' WHERE id IN (?,?)", [rid3, rid4])
rid5, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
j = M.next_job(db, r2)['job']; out = M.finish(db, dict(op='fail', id=rid5, kind='limit', retry_after_seconds=7200, error='Daily video limit reached'))
check('额度用完：不算失败，记下恢复时间', out['status'] == 'waiting' and br.check('b', 't', 'museapp', rid5)['status'] == 'running')
nx = M.next_job(db, r2)
check('恢复之前不再给它，并告诉它多久后恢复', nx['job'] is None and '120 minutes' in nx['note'], nx)
check('页面提示：在等额度、几点恢复', '额度恢复' in __import__('_mvqueue').muse_note(db), __import__('_mvqueue').muse_note(db))
check('到点后重新给', M.next_job(db, r2, now=time.time() + 7300)['job']['id'] == rid5)
# 回传方式 2：分块
class R2P(FakeR2):
    host = 'h'; store = {}
put = lambda r2, key, data, ct: R2P.store.__setitem__(key, data)
with mock.patch('_museapp.put_key', put):
    M.put_part(db, R2P(), rid5, 1, b'AAA'); M.put_part(db, R2P(), rid5, 2, b'BBB')
    for bad in ((0, b'x'), (1, b''), (1, b'x' * (M.PART_MAX + 1))):
        try:
            M.put_part(db, R2P(), rid5, *bad); check('坏分块拒绝', False)
        except ValueError:
            check(f'坏分块拒绝 n={bad[0]} {len(bad[1])} 字节', True)
with mock.patch('_museapp._exists', lambda r2, key: key in R2P.store):
    try:
        M.finish(db, dict(op='done', id=rid5, parts=3), R2P()); check('少一块就说做完：拒绝', False)
    except ValueError:
        check('少一块就说做完：拒绝', True)
    M.finish(db, dict(op='done', id=rid5, parts=2), R2P())
get = lambda u, timeout=None: types.SimpleNamespace(content=R2P.store[u.split('pub.example/')[1]])
with mock.patch('requests.get', get):
    r = br.check('b', 't', 'museapp', rid5)
check('分块交回：按顺序拼成一个文件再给 Mac', r['status'] == 'done' and list(r2.files.values())[-1] == b'AAABBB', r)
# 回传方式 3：存到 Mac 文件夹
inbox = tempfile.mkdtemp()
with mock.patch('_museapp.INBOX', inbox):
    rid6, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
    j = M.next_job(db, r2)['job']; M.finish(db, dict(op='done', id=rid6, saved_to_mac=True), r2)
    check('说存到 Mac 了、文件还没到：接着等', br.check('b', 't', 'museapp', rid6)['status'] == 'running')
    f = Path(inbox) / f'{rid6}.mp4'; f.write_bytes(b'V' * 5000); os.utime(f, (time.time() - 10, time.time() - 10))
    r = br.check('b', 't', 'museapp', rid6)
check('文件到了：传上去当作交回，原文件标记已取', r['status'] == 'done' and (Path(inbox) / f'{rid6}.mp4.taken').exists(), r)
rid4 = rid5
for bad in (dict(op='done', id='x; DROP'), dict(op='done', id=rid4, video_url='http://insecure'), dict(op='nope', id=rid4)):
    try:
        M.finish(db, bad); check(f'坏请求拒绝 {bad}', False)
    except (ValueError, LookupError):
        check(f'坏请求拒绝 {bad["op"]}', True)
check('接口密钥：派生、对的过、错的和空的不过', M.token_ok('Bearer ' + M.token_from('S'), 'S') and not M.token_ok('Bearer x', 'S')
      and not M.token_ok('', 'S') and not M.token_ok('Bearer ', ''))
spec = M.openapi('https://myvideo.fuofuo.com')
check('接口说明：两个操作、不含密钥', set(spec['paths']['/api/museapp']) == {'get', 'post'} and 'SECRET' not in str(spec))
check('没配置云端：直接说明，不假装提交', M.Bridge(None, None).submit('b', 't', dict(tool='museapp', duration=4), 'p', '1:1', [])[0] is None)

# 4 页面提示：有段在等、Muse 很久没来
db2 = LocalDB(':memory:'); M.ensure(db2); b2 = M.Bridge(db2, r2, crop=lambda d, r: d)
b2.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'p', '1:1', [])
db2.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?)', ['mac', time.time(), '{}'])
check('有段在等、Muse 从没来过：页面顶部提醒', 'Muse 还从没来过' in worker_note(db2), worker_note(db2))

# 5 整条走一遍：worker 把 museapp 分给 Muse 交接、其他照常给 Compass；Muse 在 Mac 查询之间交回
import worker as W   # noqa: E402
out = tempfile.mkdtemp(); cp = pt.FakeCompass(); db3 = LocalDB(':memory:'); b3 = M.Bridge(db3, r2, crop=lambda d, r: d)
w = W.Worker(db3, r2, 'b', 't', out, submit=cp.submit, check=cp.check, http_get=cp.get, muse=b3, log=lambda *a: None)
def fake_muse():   # 模拟 Muse 的定时任务：有活就做，交回一个能下载的链接
    while True:
        j = M.next_job(db3, r2)['job']
        if not j:
            return
        M.finish(db3, dict(op='done', id=j['id'], video_url=f'https://fake.example/{j["id"]}.mp4'))
def chk(b, k, tool, tid):
    if tool == 'museapp':
        fake_muse()
    return w.check(b, k, tool, tid)
get = lambda u: cp.get('fake://kling/x' if u.startswith('fake://') else 'fake://museapp/x')
plan2 = _core.plan({'tools': ['museapp', 'kling'], 'image_count': 2, 'resolution': '720p', 'duration': 10, 'ratio': '3:4', 'audio': False})
tasks = _core.make_tasks(plan2)
pipe = Pipeline(base='b', token='t', submit=w.submit, check=chk, get=get, outdir=out, cine=False,
                publish=lambda t, local, src: 'local://' + Path(local).name, log=lambda *a: None, check_s=0, sleep=lambda s: None)
pipe.run('J', tasks, '两张图', '3:4', pt.PHOTOS[:2], save=lambda: None, audio=False, n_img=2)
by = {t['tool']: t for t in tasks}
rows, _ = db3.q('SELECT COUNT(*) AS n FROM MyVideoMuse', [])
check('Muse 账号那条：交给 Muse、拼出成片、不花钱', by['museapp']['status'] == 'done' and Path(by['museapp']['local']).exists()
      and int(rows[0]['n']) == len(by['museapp']['segs']) and not by['museapp'].get('usd_actual'), (by['museapp'].get('status'), by['museapp'].get('error')))
check('可灵那条照常走 Compass', by['kling']['status'] == 'done' and all(c['tool'] == 'kling' for c in cp.calls), cp.calls)

print('全部通过' if ok else '有失败')
sys.exit(0 if ok else 1)

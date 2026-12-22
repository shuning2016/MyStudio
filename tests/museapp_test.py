"""自己的 Muse 账号（museapp）：Mac 记交接、Muse 取活交回、Mac 下载拼片。假存储、假 Muse，不花钱、不联网。
运行：python3 tests/museapp_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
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
check('提示词按 Muse Video 2 写（字数、写法、老毛病）', skillbook.MODEL_NOTE['museapp'] == skillbook.MODEL_NOTE['muse'] and skillbook.BUDGET['museapp'] == skillbook.BUDGET['muse'] <= 1000
      and animator.HABITS['museapp'] == animator.HABITS['muse'] and _redo.PROMPT_MAX['museapp'] >= skillbook.BUDGET['museapp'] + skillbook.REVISE_SLACK)
check('不锁结尾画面（Muse 只收首帧）', not _core.locks_end('museapp'))
check('重做也能选 Muse 账号', _redo.MODES['museapp']['tool'] == 'museapp')
check('一段最多等两天多（Compass 的还是 90 分钟）', seg_timeout('museapp') > 48 * 3600 and seg_timeout('kling') == 90 * 60)
check('交接表在允许名单里', check_tables('SELECT id FROM MyVideoMuse') is None)

# 2 交接：Mac 记一行 → Muse 取 → 传文件 → 交回 → Mac 下载校验后拿到链接
MP4 = b'\x00\x00\x00\x18ftypmp42' + b'V' * 6000
SHA = __import__('hashlib').sha256(MP4).hexdigest()
class FakeR2:
    host = 'acct.r2.cloudflarestorage.com'; bucket = 'mystudio'; key_id = 'KID'; secret = 'SECRET'; public = 'https://pub.example'
    def __init__(self): self.files = {}
    def put(self, pathname, data, ct, ttl_days=None):
        u = f'{self.public}/misc/{len(self.files)}-{Path(pathname).name}'; self.files[u] = data; return u
    def at(self, key, data): self.files[M.public_of(self, key)] = data   # Muse 直传 / 分块
    def delete(self, urls): pass
r2 = FakeR2()
def fetch(u):
    if u not in r2.files:
        raise IOError('404 ' + u)
    return r2.files[u]
db = LocalDB(':memory:'); br = M.Bridge(db, r2, crop=lambda d, r: d, get=fetch)
put_key = lambda _r2, key, data, ct: r2.at(key, data)
exists = lambda _r2, key: M.public_of(r2, key) in r2.files
P = mock.patch.multiple('_museapp', put_key=put_key, _exists=exists); P.start()
rid, err, ratio = br.submit('b', 't', dict(tool='museapp', name='Muse 我的账号', seg=1, duration=5, ratio='16:9'), 'A girl waves.', '16:9', [b'JPEG'])
check('提交：给一个交接号，首帧图传到公网', rid and rid.startswith('mu-') and not err and ratio == '16:9' and len(r2.files) == 1, (rid, err))
check('还没人取：在跑', br.check('b', 't', 'museapp', rid)['status'] == 'running')
nx = M.next_job(db, r2)
j = nx['job']
check('Muse 取到：提示词、首帧、秒数、画幅、上传地址都有', j and j['id'] == rid and j['prompt'] == 'A girl waves.' and j['duration'] == 5 and j['aspect_ratio'] == '16:9'
      and j['image_url'] in r2.files and 'X-Amz-Signature=' in j['upload_url'] and 'X-Amz-Expires=259200' in j['upload_url'] and 'instructions' in nx, nx)
check('同一条不会被取两次（重复叫醒不重复生成）', M.next_job(db, r2)['job'] is None)
check('记下 Muse 来过', M.last_seen(db) is not None and M.last_seen(db) < 5)
j2 = M.get_job(db, r2, rid)['job']
check('再看一次手上这条：同一个上传地址键、不改状态', j2['id'] == rid and j2['upload_url'].split('?')[0] == j['upload_url'].split('?')[0] and M._row(db, rid)['status'] == 'working')
try:
    M.finish(db, dict(op='done', id=rid), r2); check('没传文件就说做完：拒绝', False)
except ValueError as e:
    check('没传文件就说做完：拒绝并说明', 'upload_url' in str(e))
M.progress(db, dict(id=rid, stage='generating')); M.progress(db, dict(id=rid, stage='upload_start', way='put'))
r2.at(M._row(db, rid)['result_key'], MP4)
out = M.finish(db, dict(op='done', id=rid, way='put', sha256=SHA, size_bytes=len(MP4)), r2)
r = br.check('b', 't', 'museapp', rid)
v = M._row(db, rid)['deliveries']['put']['verified']
check('交回后：Mac 下载校验 SHA256 一致，拿到 R2 上的成片、花费 0', r['status'] == 'done' and r['video_url'].startswith('https://pub.example/ref/muse-out-' + rid) and r['usd'] == 0
      and v['ok'] and v['matches_reported'] and v['size'] == len(MP4), (r, v))
check('重复交回：不报错、告诉它已经做完', M.finish(db, dict(op='done', id=rid), r2)['status'] == 'done')
ev = [e['what'] for e in M._row(db, rid)['events']]
check('时间线：提交、取走、生成、上传、交回、校验、可播放都有时间', all(x in ev for x in ('submitted', 'claimed', 'generating', 'upload_start', 'delivered', 'done', 'verified', 'playable')), ev)
for bad in (dict(id=rid, stage='nope'), dict(id=rid, stage='upload_start', way='ftp'), dict(id='x', stage='generating')):
    try:
        M.progress(db, bad); check(f'坏进度拒绝 {bad}', False)
    except ValueError:
        check(f'坏进度拒绝 {bad.get("stage")}/{bad.get("way")}', True)
rx, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
M.next_job(db, r2); r2.at(M._row(db, rx)['result_key'], b'not a video' * 200)
M.finish(db, dict(op='done', id=rx, way='put', sha256='0' * 64), r2)
r = br.check('b', 't', 'museapp', rx)
check('交回的文件和 Muse 报的 SHA256 对不上：不当成片，这段失败并说清原因', r['status'] == 'failed' and 'SHA256' in r['error']
      and not M._row(db, rx)['deliveries']['put']['verified']['ok'], r)
db.q("UPDATE MyVideoMuse SET status='failed' WHERE id=?", [rx])

# 3 失败、放回、不过期、额度
rid2, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='9:16'), 'P', '9:16', [])
check('没有照片：文生视频，不传图', M.next_job(db, r2)['job']['image_url'] is None)
M.finish(db, dict(op='fail', id=rid2, error='Video 2 not available'))
r = br.check('b', 't', 'museapp', rid2)
check('Muse 说做不了：这一段失败并带原因', r['status'] == 'failed' and 'Video 2 not available' in r['error'], r)
rid3, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
t0 = time.time(); M.next_job(db, r2, now=t0)
M.progress(db, dict(id=rid3, stage='generating'), now=t0 + M.RECLAIM_S - 600)
check('一直在报进度：两小时到了也不收回', M.next_job(db, r2, now=t0 + M.RECLAIM_S + 60)['job'] is None)
j = M.next_job(db, r2, now=t0 + 2 * M.RECLAIM_S)['job']
check('两小时没心跳：同一任务号放回去重新给', j and j['id'] == rid3 and 'requeued' in [e['what'] for e in M._row(db, rid3)['events']])
for k in range(6):
    M.next_job(db, r2, now=t0 + (k + 3) * (M.RECLAIM_S + 60))
check('取走几次都没交：也不判失败，一直排着', br.check('b', 't', 'museapp', rid3)['status'] == 'running')
rid4, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
with mock.patch('_museapp.time.time', return_value=time.time() + 30 * 86400):
    r = br.check('b', 't', 'museapp', rid4)
check('等多久都不判失败（Shuning：不许卡住、不许切别的模型）', r['status'] == 'running', r)
db.q("UPDATE MyVideoMuse SET status='done' WHERE id IN (?,?)", [rid3, rid4])
rid5, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
j = M.next_job(db, r2)['job']; out = M.finish(db, dict(op='fail', id=rid5, kind='limit', retry_after_seconds=7200, error='Daily video limit reached'))
check('额度用完：不算失败，记下恢复时间', out['status'] == 'waiting' and br.check('b', 't', 'museapp', rid5)['status'] == 'running')
nx = M.next_job(db, r2)
check('恢复之前不再给它，并告诉它多久后恢复', nx['job'] is None and '120 minutes' in nx['note'], nx)
import _mvqueue as Q   # noqa: E402
Q._MV = type('NoCache', (dict,), {'get': lambda self, k: None})()   # 测试里时间是假的：不复用页面状态
check('页面提示：等 Muse 额度，几点恢复', '等 Muse 额度' in Q.muse_note(db) and '恢复' in Q.muse_note(db), Q.muse_note(db))
with mock.patch('_museapp.time.time', return_value=time.time() + 7300), mock.patch('_mvqueue.time.time', return_value=time.time() + 7300):
    check('额度恢复了、Muse 还没来：提示发叫醒邮件', '叫醒邮件' in Q.muse_note(db), Q.muse_note(db))
    br.watch()
check('额度恢复时刻记进时间线（wake_due）', 'wake_due' in [e['what'] for e in M._row(db, rid5)['events']])
check('到点后重新给，同一任务号', M.next_job(db, r2, now=time.time() + 7300)['job']['id'] == rid5)
# 回传方式 2：分块
M.put_part(db, r2, rid5, 1, MP4[:3000]); M.put_part(db, r2, rid5, 2, MP4[3000:])
for bad in ((0, b'x'), (1, b''), (1, b'x' * (M.PART_MAX + 1))):
    try:
        M.put_part(db, r2, rid5, *bad); check('坏分块拒绝', False)
    except ValueError:
        check(f'坏分块拒绝 n={bad[0]} {len(bad[1])} 字节', True)
try:
    M.finish(db, dict(op='done', id=rid5, way='parts', parts=3), r2); check('少一块就说做完：拒绝', False)
except ValueError:
    check('少一块就说做完：拒绝', True)
M.finish(db, dict(op='done', id=rid5, parts=2, sha256=SHA), r2)
r = br.check('b', 't', 'museapp', rid5)
check('分块交回：按顺序拼成一个文件、SHA256 对上再给 Mac', r['status'] == 'done' and r2.files[r['video_url']] == MP4, r)
# 回传方式 3：存到 Mac 文件夹
inbox = tempfile.mkdtemp()
with mock.patch('_museapp.INBOX', inbox):
    rid6, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', [])
    j = M.next_job(db, r2)['job']; M.finish(db, dict(op='done', id=rid6, saved_to_mac=True), r2)
    check('说存到 Mac 了、文件还没到：接着等', br.check('b', 't', 'museapp', rid6)['status'] == 'running')
    f = Path(inbox) / f'{rid6}.mp4'; f.write_bytes(MP4); os.utime(f, (time.time() - 10, time.time() - 10))
    r = br.check('b', 't', 'museapp', rid6)
check('文件到了：传上去当作交回，原文件改名为已取（不删）', r['status'] == 'done' and (Path(inbox) / f'{rid6}.mp4.taken').exists(), r)

# 3b 测试任务：三条路各交一遍、各自校验；模拟额度用完 10 分钟后自动恢复
with mock.patch('_museapp.INBOX', inbox):
    rt, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=5, ratio='16:9'), 'P', '16:9', [], test=dict(ways=['put', 'parts', 'mac'], sim_limit=True))
    t0 = time.time()
    nx = M.next_job(db, r2, now=t0)
    check('模拟额度：第一次来取时说额度用完、10 分钟后恢复', nx['job'] is None and '10 minutes' in nx['note'] and M._row(db, rt)['not_before'] >= t0 + 590, nx)
    check('模拟额度：页面显示等额度', '等 Muse 额度' in Q.muse_note(db), Q.muse_note(db))
    j = M.next_job(db, r2, now=t0 + 601)['job']
    check('10 分钟后同一任务号给出来，只模拟一次', j and j['id'] == rt and j['test'] and j['ways'] == ['put', 'parts', 'mac'] and 'ALL' in j['hand_back'])
    check('已经取走：再叫醒也不会给第二次', M.next_job(db, r2, now=t0 + 700)['job'] is None)
    r2.at(M._row(db, rt)['result_key'], MP4)
    o = M.finish(db, dict(op='done', id=rt, way='put', sha256=SHA, size_bytes=len(MP4)), r2)
    check('交了一条：告诉它还差哪几条，任务不算完成', o['still_to_do'] == ['parts', 'mac'] and M._row(db, rt)['status'] == 'working', o)
    M.put_part(db, r2, rt, 1, MP4)
    M.finish(db, dict(op='done', id=rt, way='parts', parts=1, sha256=SHA, size_bytes=len(MP4)), r2)
    M.progress(db, dict(id=rt, stage='upload_start', way='mac'))
    o = M.finish(db, dict(op='done', id=rt, way='mac', sha256=SHA, size_bytes=len(MP4)), r2)
    check('三条都交了：完成', o['still_to_do'] == [] and M._row(db, rt)['status'] == 'done', o)
    br.watch()
    dl = M._row(db, rt)['deliveries']
    check('Mac 文件还没到：直传和分块先校验、Mac 那条等着', dl['put']['verified']['ok'] and dl['parts']['verified']['ok'] and 'verified' not in dl['mac'], dl)
    f = Path(inbox) / f'{rt}.mp4'; f.write_bytes(MP4); os.utime(f, (time.time() - 10, time.time() - 10))
    br.watch()
dl = M._row(db, rt)['deliveries']; ev = M._row(db, rt)['events']
check('三条路都校验通过：大小、SHA256 和 Muse 报的一致，记下下载耗时', all(dl[w]['verified']['ok'] and dl[w]['verified']['matches_reported'] and dl[w]['verified']['size'] == len(MP4)
                                                    and 'ms' in dl[w]['verified'] for w in ('put', 'parts', 'mac')), dl)
check('时间线：模拟额度、取走、三次交回、三次校验、可播放', [e['what'] for e in ev].count('verified') == 3 and [e['what'] for e in ev].count('delivered') == 3
      and 'sim_limit' in [e['what'] for e in ev] and 'playable' in [e['what'] for e in ev])
rf, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=5, ratio='16:9'), 'P', '16:9', [], test=dict(ways=['put', 'parts']))
M.next_job(db, r2); M.progress(db, dict(id=rf, stage='upload_failed', way='put', note='403 from host'))
M.put_part(db, r2, rf, 1, MP4); M.finish(db, dict(op='done', id=rf, way='parts', parts=1, sha256=SHA), r2)
check('一条路失败、另一条成功：任务完成，失败原因留着', M._row(db, rf)['status'] == 'done' and '403' in M._row(db, rf)['deliveries']['put']['failed'])
br.watch()
check('一条路失败收尾：巡查照样记「可播放」', 'playable' in [e['what'] for e in M._row(db, rf)['events']])
rg, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=5, ratio='16:9'), 'P', '16:9', [], test=dict(ways=['put', 'mac']))
M.next_job(db, r2); r2.at(M._row(db, rg)['result_key'], MP4)
M.finish(db, dict(op='done', id=rg, way='put', sha256=SHA), r2); br.watch()
M.progress(db, dict(id=rg, stage='upload_failed', way='mac', note='no Mac access')); br.watch()
check('先交成功、最后报失败收尾：也记「可播放」', M._row(db, rg)['status'] == 'done' and 'playable' in [e['what'] for e in M._row(db, rg)['events']])
P.stop()

rb, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'P', '1:1', []); M.next_job(db, r2)
for bad in (dict(op='done', id='x; DROP'), dict(op='done', id=rb, video_url='http://insecure'), dict(op='done', id=rb, way='put', sha256='xyz'), dict(op='nope', id=rb)):
    try:
        M.finish(db, bad); check(f'坏请求拒绝 {bad}', False)
    except (ValueError, LookupError):
        check(f'坏请求拒绝 {bad["op"]}', True)
check('接口密钥：派生、对的过、错的和空的不过', M.token_ok('Bearer ' + M.token_from('S'), 'S') and not M.token_ok('Bearer x', 'S')
      and not M.token_ok('', 'S') and not M.token_ok('Bearer ', ''))
spec = M.openapi('https://myvideo.fuofuo.com')
check('接口说明：两个操作、不含密钥', set(spec['paths']['/api/museapp']) == {'get', 'post'} and 'SECRET' not in str(spec))
check('说明里写明：不删文件、不发邮件、不付费', all(x in M.GUIDE for x in ('Never delete files', 'never send email', 'never pay')))
check('没配置云端：直接说明，不假装提交', M.Bridge(None, None).submit('b', 't', dict(tool='museapp', duration=4), 'p', '1:1', [])[0] is None)

# 4 页面提示：有段在等、Muse 很久没来；叫醒邮件链接
db2 = LocalDB(':memory:'); M.ensure(db2); b2 = M.Bridge(db2, r2, crop=lambda d, r: d)
r7, _, _ = b2.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='1:1'), 'p', '1:1', [])
db2.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?)', ['mac', time.time(), '{}'])
check('刚提交：说在等 Muse 来取，不说没响应', '在等 Muse' in worker_note(db2) and '没响应' not in worker_note(db2), worker_note(db2))
check('没配置收件地址：不给叫醒链接', Q.muse_wake(db2) is None)
M.save_mail_cfg(db2, 'me@example.com')
w = Q.muse_wake(db2)
check('叫醒链接：写好标题和正文（任务号、取任务说明）', w.startswith('mailto:me@example.com?subject=') and r7 in w and 'nextJob' in __import__('urllib.parse').parse.unquote(w), w)
with mock.patch('_museapp.time.time', return_value=time.time() + 1900):
    check('半小时没来：页面显示 Muse 没响应', 'Muse 没响应' in worker_note(db2), worker_note(db2))
M.next_job(db2, r2)
with mock.patch('_museapp.time.time', return_value=time.time() + 1900):
    check('取走后半小时没动静：也显示没响应', 'Muse 没响应' in worker_note(db2), worker_note(db2))
M.progress(db2, dict(id=r7, stage='generating'))
check('正在做：显示 Muse 正在做', 'Muse 正在做' in worker_note(db2), worker_note(db2))

# 5 整条走一遍：worker 把 museapp 分给 Muse 交接、其他照常给 Compass；Muse 在 Mac 查询之间交回
import worker as W   # noqa: E402
out = tempfile.mkdtemp(); cp = pt.FakeCompass(); db3 = LocalDB(':memory:'); b3 = M.Bridge(db3, r2, crop=lambda d, r: d, get=lambda u: MP4)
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

check('云端读回字符串 \'0\'：不是测试任务', not M._is_test({'test': '0'}) and M._is_test({'test': '1'}) and M._is_test({'test': 1}) and not M._is_test({}))
print('全部通过' if ok else '有失败')
sys.exit(0 if ok else 1)

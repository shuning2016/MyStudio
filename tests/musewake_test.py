"""叫醒邮件自动发：只发给 Muse Mail、什么时候发、总量保护。假发信，不联网。
运行：python3 tests/musewake_test.py"""
import os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api')]
import _museapp as M, musewake as W   # noqa: E402
from _mvqueue import LocalDB           # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)


class R2:
    host = 'h'; bucket = 'b'; key_id = 'k'; secret = 's'; public = 'https://pub.example'
    def put(self, *a, **k): return 'https://pub.example/x'


ENV = dict(MUSE_MAIL='me@muse.ai', MUSE_SENDER='me@gmail.com', MUSE_SENDER_PASSWORD='app-pass')
db = LocalDB(':memory:'); M.ensure(db); r2 = R2(); br = M.Bridge(db, r2)
mails = []
w = W.Waker(db, ENV, send=lambda *a: mails.append(a), log=lambda *a: None)
check('三项都配了：自动发', w.on)
check('应用专用密码带空格：去掉再用', W.Waker(db, dict(ENV, MUSE_SENDER_PASSWORD='abcd efgh ijkl mnop'), log=lambda *a: None).pw == 'abcdefghijklmnop')
check('少配一项：不自动发', not W.Waker(db, dict(ENV, MUSE_SENDER_PASSWORD=''), log=lambda *a: None).on)
check('收件人不是 @muse.ai：不自动发', not W.Waker(db, dict(ENV, MUSE_MAIL='someone@gmail.com'), log=lambda *a: None).on)
try:
    W.smtp_send('a@gmail.com', 'p', 'friend@gmail.com', 's', 'b'); check('发给别人：拒绝', False)
except PermissionError:
    check('发给别人：拒绝（其他邮件要先经 Shuning 授权）', True)

t0 = time.time()
check('没有任务：不发', w.tick(t0) is None and not mails)
rid, _, _ = br.submit('b', 't', dict(tool='museapp', seg=0, duration=5, ratio='16:9'), 'P', '16:9', [])
check('新任务：发一封，只发给 Muse Mail，正文带任务号', w.tick(t0 + 1) == rid and mails[-1][2] == 'me@muse.ai' and rid in mails[-1][4] and mails[-1][3] == M.WAKE_SUBJECT, mails)
check('时间线记下自动叫醒', any(e['what'] == 'wake_sent' and e.get('by') == 'MyStudio 自动' for e in M._row(db, rid)['events']))
import _mvqueue as Q   # noqa: E402
check('页面：显示已发叫醒邮件，不再叫 Shuning 手动发', '已发叫醒邮件' in Q.muse_note(db), Q.muse_note(db))
check('同一段不重复发', w.tick(t0 + 200) is None and len(mails) == 1)
check('半小时没响应：再发一封', w.tick(t0 + M.NO_REPLY_S + 5) == rid and len(mails) == 2)
check('之后 30 分钟内不再发', w.tick(t0 + M.NO_REPLY_S + 600) is None and len(mails) == 2)
# Muse 取走、报额度用完、恢复后再叫醒
M.next_job(db, r2, now=t0 + M.NO_REPLY_S + 700)
M.finish(db, dict(op='fail', id=rid, kind='limit', retry_after_seconds=3600), now=t0 + M.NO_REPLY_S + 800)
check('等额度期间不发', w.tick(t0 + M.NO_REPLY_S + 2000) is None and len(mails) == 2)
check('额度恢复：自动叫醒', w.tick(t0 + M.NO_REPLY_S + 800 + 3600 + 20) == rid and len(mails) == 3)
# 总量保护
db2 = LocalDB(':memory:'); M.ensure(db2); b2 = M.Bridge(db2, r2); m2 = []
w2 = W.Waker(db2, ENV, send=lambda *a: m2.append(a), log=lambda *a: None)
for _ in range(20):
    b2.submit('b', 't', dict(tool='museapp', seg=0, duration=5, ratio='16:9'), 'P', '16:9', [])
t = time.time()
w2.tick(t); check('两封之间至少 2 分钟', w2.tick(t + 30) is None and len(m2) == 1)
for k in range(1, 25):
    w2.tick(t + k * 125)
check('每小时最多 15 封', len(m2) == W.PER_HOUR == 15, len(m2))
# 发信失败：记下原因，不每 15 秒重试
db3 = LocalDB(':memory:'); M.ensure(db3); b3 = M.Bridge(db3, r2)
r3, _, _ = b3.submit('b', 't', dict(tool='museapp', seg=0, duration=5, ratio='16:9'), 'P', '16:9', [])
def boom(*a): raise OSError('auth failed')
w3 = W.Waker(db3, ENV, send=boom, log=lambda *a: None)
w3.tick(t); w3.tick(t + 15)
ev = [e['what'] for e in M._row(db3, r3)['events']]
check('发信失败：记进时间线，2 分钟内不重试', ev.count('wake_failed') == 1, ev)

print('全部通过' if ok else '有失败')
sys.exit(0 if ok else 1)

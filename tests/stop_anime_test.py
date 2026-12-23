"""停止按钮：动画写分镜、画图时停，不能停别人的（2026-12-23）。不联网、不花钱。
运行：python3 tests/stop_anime_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import contextlib, io, sys, threading, time
with contextlib.redirect_stdout(io.StringIO()):
    import anime_test as T                        # noqa: E402
from _job import read_job                         # noqa: E402
from _jobs import handle_post                     # noqa: E402
from _owner import Owned                          # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')
def raises(fn, exc):
    try: fn()
    except exc as e: return str(e) or 'x'
    return ''
stop = lambda db, jid: handle_post(db, dict(op='stop', id=jid))
def until(fn, s=60):
    end = time.time() + s
    while time.time() < end:
        if fn(): return True
        time.sleep(.02)
    return False

# ---------- 写分镜、动画画图时停；不能停别人的 ----------
db, me, blob, vid, ai, w, L = T.setup()
j = T.A(me, op='new', story='x', duration=15); jid = j['id']
check('别人的任务停不了', raises(lambda: stop(Owned(db, 'u2'), jid), LookupError))
j = stop(me, jid); check('写分镜前停：没写成，可以再写', j['status'] == 'plan_failed' and '停止' in j['error'])
T.A(me, op='replan', id=jid); T.drain(w); check('（再写一次照常）', read_job(me, jid)['status'] == 'planned')
gate = threading.Event(); real = w.anime._shot; seen = []
def shot(job, i, f, save):
    seen.append(i)
    if len(seen) > 1: gate.wait(60)
    return real(job, i, f, save)
w.anime._shot = shot; T.A(me, op='draw', id=jid); w.tick(); until(lambda: len(seen) > 1 and any(f['v'] for f in read_job(me, jid)['params']['frames']))
j = stop(me, jid); fr = j['params']['frames']
check('画图中停：画好的留着，回到看图', j['status'] == 'drawn' and any(f['v'] for f in fr) and not any(f['status'] in ('todo', 'drawing') for f in fr), [f['status'] for f in fr])
gate.set(); check('画图线程退出', until(lambda: not w.active)); check('没有接着画完', read_job(me, jid)['params']['frames'] == fr)
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

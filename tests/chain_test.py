"""镜头一镜接一镜（2026-12-22）：同场景的镜头用上一镜视频真实的最后一帧重画开头；Muse 取走 10 分钟没开始就重新排队；换镜时人不见了要有交代。
假接口 + ffmpeg 真视频，不联网、不花钱。运行：python3 tests/chain_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import contextlib, io, json, sys, time
with contextlib.redirect_stdout(io.StringIO()):
    import anime_test as T                    # noqa: E402  复用同一套假接口（它自己的检查在它自己那一套里看）
from _anime import chained, clean, missing_people, notes_of   # noqa: E402
from _job import read_job                     # noqa: E402
from _mvqueue import LocalDB                  # noqa: E402
from pipeline import scout_pick               # noqa: E402
import _museapp as M, musewake as W           # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')
txt = lambda r: ' '.join(x.get('text', '') for x in r)
GRAY = T.PIC['gray']


def film(tool='kling', prep=lambda *a: None):
    """画好图 → 换一种颜色（后面重画的开头和原图分得开）→ 生成。"""
    T.PIC['gray'] = GRAY; db, me, blob, vid, ai, w, L = T.setup(); logs = []; w.anime.log = w.pipe.log = lambda *a: logs.append(' '.join(map(str, a)))
    j = T.A(me, op='new', story='x', duration=15); jid = j['id']; T.drain(w); T.A(me, op='draw', id=jid); T.drain(w)
    T.PIC['gray'] = T.PIC['red']; q = T.A(me, op='quote', id=jid, tool=tool); n = len(ai.refs); prep(ai, vid, w)
    T.A(me, op='make', id=jid, tool=tool, expect=q['usd'], accept_problems=True); T.drain(w); j = read_job(me, jid)
    return j, j['tasks'][0], vid, ai, q, n, logs, w


# ---------- 1 真实尾帧接下一镜 ----------
j, t, vid, ai, q, n, logs, w = film()
s = t['segs']; new = ai.refs[n:]
check('同场景的第 2、3 镜都接上一镜，第 1 镜不接', [bool(x.get('chain')) for x in s] == [False, True, True])
check('按顺序一镜一镜拍', [x['task']['seg'] for x in vid.full] == [0, 1, 2], [x['task']['seg'] for x in vid.full])
check('每个接缝重画一张，拿的是上一镜真实的最后一帧，不拿原分镜图改', len(new) == 2 and all('REAL last frame of the previous shot' in txt(r) and 'EDIT TASK' not in txt(r) for r in new), len(new))
check('交给视频模型的就是重画的那张', all(x['chain_frame']['used'] for x in s[1:]) and vid.full[1]['images'][0] != vid.full[0]['images'][0], [x.get('chain_frame') for x in s])
check('用户选的分镜图没动', all(len(f['v']) == 1 and f['pick'] == 0 for f in j['params']['frames']))
check('照新的开头重写这一镜的提示词', s[1].get('prompt_en') and s[2].get('prompt_en') and j['status'] == 'done', j.get('error'))
check('报价算上每个接缝多画的一张', q['chain'] == 2, q)
f = w.out / f'{j["id"]}_photo2.jpg'
check('单镜重做时用的也是重画的开头', f.is_file() and f.read_bytes() == open(s[1]['chain_frame']['local'], 'rb').read())

def broken(ai, vid, w): ai.img_code = 403
j, t, vid, ai, q, n, logs, w = film(prep=broken)
check('画图接口连不上：用原来的分镜图，片子照样出', j['status'] == 'done' and not any(x['chain_frame']['used'] for x in t['segs'][1:]) and len(vid.full) == 3, j.get('error'))
def worse(ai, vid, w): ai.problems = [['少了一个人'], ['还是少了一个人']]
j, t, vid, ai, q, n, logs, w = film(prep=worse)
check('重画的开头硬伤更多：不用它', t['segs'][1]['chain_frame']['used'] is False and t['segs'][2]['chain_frame']['used'] is True and j['status'] == 'done', t['segs'][1].get('chain_frame'))
def lost(ai, vid, w): vid.bad = {0}
j, t, vid, ai, q, n, logs, w = film(prep=lost)
check('上一镜没拍成：不死等，用原来的分镜图接着拍', [x['task']['seg'] for x in vid.full] == [0, 1, 2] and 'chain_frame' not in t['segs'][1] and j['status'] == 'done', j.get('error'))
T.PIC['gray'] = GRAY
sh = [dict(loc='S1'), dict(loc='S1'), dict(loc='S2'), dict(loc='S2', fade=True)]
check('换场景、黑场进来的不接', [chained(sh, i) for i in range(4)] == [False, True, False, False])
seg = lambda i, c: dict(i=i, first=i, last=None, duration=5, beat='走，跑，跳，叫' if i else '走', **({'chain': True} if c else {}))
check('先试拍的只从不用等的镜头里挑', scout_pick(dict(anime=True, tool='museapp', segs=[seg(0, 0), seg(1, 1), seg(2, 1)])) == 0)

# ---------- 2 Muse 取走没开始 ----------
class R2:
    host = 'h'; key_id = 'k'; secret = 's'; bucket = 'b'; public = 'https://r2.test'
    def put(self, p, d, c, ttl_days=None): return 'https://r2.test/' + p
def queue():
    db = LocalDB(':memory:'); M.ensure(db); br = M.Bridge(db, R2()); M.presign_put = lambda *a, **k: 'https://put.test'
    rid = br.submit('b', 't', dict(tool='museapp', seg=0, duration=4, ratio='16:9'), 'P', '16:9', [])[0]; mails = []
    return db, rid, mails, W.Waker(db, dict(MUSE_MAIL='me@muse.ai', MUSE_SENDER='a@gmail.com', MUSE_SENDER_PASSWORD='p'), send=lambda *a: mails.append(a), log=lambda *a: None)
st = lambda db, rid: M._row(db, rid)['status']
db, rid, mails, wk = queue(); t0 = time.time()
wk.tick(t0 + 1); M.next_job(db, R2(), now=t0 + 60)
wk.tick(t0 + 60 + 590); check('不到 10 分钟：不动', st(db, rid) == 'working' and len(mails) == 1)
wk.tick(t0 + 60 + 610); check('10 分钟没开始：放回队里，马上再叫醒', st(db, rid) == 'waiting' and len(mails) == 2, (st(db, rid), len(mails)))
M.progress(db, dict(id=rid, stage='generating'), now=t0 + 700); check('放回后它才开始做：还算它的，不给第二次', st(db, rid) == 'working' and M.next_job(db, R2(), now=t0 + 710)['job'] is None)
wk.tick(t0 + 700 + 1500); check('已经开始生成：不按 10 分钟收回', st(db, rid) == 'working')
db, rid, mails, wk = queue(); now = time.time() + 1
for _ in range(12):
    M.next_job(db, R2(), now=now); now += 620; wk.tick(now)
check('一直取走不做：最多快速放回 5 次，不会没完没了发邮件', sum(e['what'] == 'requeued' for e in M._row(db, rid)['events']) == M.STALL_MAX and len(mails) <= M.STALL_MAX + 3, len(mails))
db, rid, mails, wk = queue(); now = time.time(); M.next_job(db, R2(), now=now); M.requeue_stalled(db, now + 601)
M.finish(db, dict(op='done', id=rid, video_url='https://x.test/video.mp4'), now=now + 620); check('放回以后才交来的成片：照收', st(db, rid) == 'done')

# ---------- 3 换镜时人不见了要有交代 ----------
def shot(who, cam, frame='画面', action='走', extras=(), **k):
    return dict(sec=4, loc='S1', who=list(who), extras=list(extras), frame=frame, action=action, cam=cam, line='', end='', items=[], tone='', sfx=[], fade=False, **k)
ALL = ['爸爸', '妈妈', '姐姐', '妹妹', '小黑']; X = ['一只棕色柴犬', '戴草帽的路人']
mp = lambda *shots: missing_people(dict(shots=list(shots)))
check('远景切到中景，三个人没交代', mp(shot(ALL, '远景'), shot(['小黑', '妹妹'], '中景')) == [(1, ['爸爸', '妈妈', '姐姐'])])
check('写了在镜头外左边：算交代', not mp(shot(ALL, '远景'), shot(['小黑', '妹妹'], '中景', frame='两只狗对着；爸爸、妈妈和姐姐在镜头外左边')))
check('配角不见了也要交代（中景）', mp(shot(['小黑'], '近景', extras=X), shot(['小黑'], '中景')) == [(1, ['柴犬', '路人'])])
check('上一镜写了离开：算交代', not mp(shot(['小黑'], '近景', extras=X, action='路人把柴犬牵走，路人和柴犬往右走远'), shot(['小黑'], '中景')))
check('近景、特写只拍一部分人：不管', not mp(shot(ALL, '远景'), shot(['小黑'], '近景'), shot(['妈妈'], '特写')))
check('结束时已经不在的人不算', not mp(shot(['小黑', '妈妈'], '近景', end_who=['小黑']), shot(['小黑'], '中景')))
db, me, blob, vid, ai, w, L = T.setup(); ros = T.roster(me, 'C')
sb = clean(dict(T.BOARD, shots=[dict(sec=5, loc='L1', who=['小明', '阿花'], frame='两个都在', action='看窗外', cam='全景', line=''), dict(sec=5, loc='L1', who=['小明'], frame='小明坐着', action='小明笑', cam='中景', line='')]), ros)
job = dict(id='x', params=dict(roster=ros)); asked = []
def chat(c, **k): asked.append(c[0]['text']); return json.dumps(ans, ensure_ascii=False)
w.planner.chat = chat
ans = dict(shots=[dict(shot=2, who=['小明'], frame='小明坐着，阿花在镜头外左边', action='小明笑')])
fix = w.anime._account(job, sb); check('写分镜时自动补交代，只改那一镜的文字', '阿花在镜头外左边' in fix['shots'][1]['frame'] and fix['shots'][0] == sb['shots'][0] and '第 2 镜：阿花' in asked[0] and not any('凭空' in x for x in fix['warns']), fix['warns'])
ans = dict(shots=[]); check('没补好：用原来的，分镜页照样提醒', w.anime._account(job, sb) is sb and any('凭空' in x for x in notes_of(sb)))
ans = '乱写'; check('回答坏了：用原来的', w.anime._account(job, sb) is sb)
n = len(asked); w.anime._account(job, fix); check('本来就有交代：不多问', len(asked) == n)

print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

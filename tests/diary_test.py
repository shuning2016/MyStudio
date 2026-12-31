"""日记变漫画（diary.py）：排队、画、重试、交图、视频、存素材。假模型、假网站、假 Muse，不花钱、不联网（排版用本机 Chrome）。
运行：python3 tests/diary_test.py"""
import _cleanup  # noqa: F401,E402
import io, json, os, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import requests                                             # noqa: E402
from PIL import Image                                       # noqa: E402
import _library as lib                                      # noqa: E402
import diary as D                                           # noqa: E402
from _mvqueue import LocalDB, check_tables                   # noqa: E402
from _owner import Owned, migrate                            # noqa: E402
from maclib import MacLibrary                                # noqa: E402
from planner import PlanError                                # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)


td = Path(tempfile.mkdtemp()); db = LocalDB(td / 'a.db'); logs = []
db.q('CREATE TABLE IF NOT EXISTS DiaryArt (id TEXT PRIMARY KEY, entryId TEXT, ownerId TEXT, author TEXT, day TEXT, title TEXT, body TEXT, rev INTEGER, status TEXT, error TEXT, videoStatus TEXT, '
     "videoError TEXT, onFrame INTEGER, frameUntil REAL, images TEXT DEFAULT '[]', videoKey TEXT, museId TEXT, storyboard TEXT, saveStatus TEXT DEFAULT 'none', saveError TEXT, queuedAt REAL, claimedAt REAL, updatedAt REAL)", [])
lib.ensure_schema(db); migrate(db)
library = MacLibrary(db, td / 'library', None, log=lambda *a: logs.append(a)); library.diary_dir = td / 'out' / 'diary'

def png(color):
    b = io.BytesIO(); Image.new('RGB', (1600, 1200), color).save(b, 'PNG'); return b.getvalue()

ROS = dict(chars={'王珂': dict(front='f1', face='f2', outfits={'校服': 'o1'}), '西花': dict(front='f3', side='f4', outfits={})}, lineup='l', notes='说明')
SCN = [dict(id='s1', name='海边', note='海')]
BOARD = dict(panels=[dict(who=[dict(name='王珂', outfit='校服'), dict(name='路人', outfit='x')], scene='s1', art=f'a girl {n}', caption=f'第{n}格', lines=[dict(who='王珂', text='走吧<b>！')]) for n in range(1, 5)], ending='晚安', video='[0-4s] she runs')

class Anime:
    def __init__(self): self.n = 0; self.parts = []; self.fail = 0; self.lock = threading.Lock()
    def account_out(self, owner): return '走 Compass'
    def _ref(self, a): return {'ref': a}
    def _image(self, parts, ratio, owner=None):
        with self.lock:
            self.n += 1; self.parts.append(parts); bad = self.fail > 0; self.fail -= bad
        if bad: raise PlanError('画不出来')
        return png((200, 220, 40 * (self.n % 5))), 0.07

class Plan:
    def __init__(self): self.asks = []; self.bad = ['', '', '', '']; self.junk = 0
    def chat(self, content, step=''):
        self.asks.append((step, content))
        if self.junk:
            self.junk -= 1; return '写不出来'
        if step == '写分镜': return json.dumps(BOARD)
        bad, self.bad = self.bad, [''] * 4
        return json.dumps(dict(panels=[dict(bad=b, bubbles=[dict(x=200, y=10, mx=50, my=60)]) for b in bad]))

class Resp:
    def __init__(self, code, d=None, content=b''): self.status_code, self.d, self.content = code, d, content
    def json(self): return self.d
    def raise_for_status(self): pass

class Site:
    def __init__(self): self.files = {}; self.code = 200; self.down = False; self.auth = set()
    def post(self, url, headers=None, json=None, timeout=None):
        if self.down: raise requests.ConnectionError('x')
        self.auth.add(headers['Authorization'])
        return Resp(self.code, dict(url='put:' + json['name'], key=f'diary/{json["id"]}/{json["rev"]}/{json["name"]}', contentType='image/jpeg'))
    def put(self, url, data=None, headers=None, timeout=None): self.files[url[4:]] = data; return Resp(200)

class Muse:
    def __init__(self): self.sent = []; self.state = dict(status='running')
    def submit(self, *a): self.sent.append(a); return f'mu-{len(self.sent)}', None, '4:3'
    def check(self, *a): return self.state

anime, plan, site, muse = Anime(), Plan(), Site(), Muse(); reach = ['']
clip = td / 'clip.mp4'
import subprocess                                           # noqa: E402
from pipeline import ffmpeg_bin                              # noqa: E402
subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=size=960x720:rate=10:duration=1', '-pix_fmt', 'yuv444p', str(clip)], check=True)

def make():
    d = D.Diary(db, library, anime, muse, 'https://site/', 'K', td / 'out', lambda who: Owned(db, who or 'boss'), log=lambda *a: logs.append(a), reach=lambda: reach[0],
                post=site.post, put=site.put, get=lambda u, timeout=0: Resp(200, content=clip.read_bytes()), planner=plan)
    d.cast = lambda: (ROS, SCN)
    return d
def add(i, **kv):
    r = dict(id=i, entryId=i, ownerId='u1', author='王珂', day='2026-12-31', title='<打球>', body='今天下楼打球。', rev=1, status='queued', videoStatus='none', onFrame=1, saveStatus='none', queuedAt=time.time(), updatedAt=0, **{}) | kv
    db.q(f'INSERT INTO DiaryArt ({",".join(r)}) VALUES ({",".join("?" * len(r))})', list(r.values()))
def row(i): return db.q('SELECT * FROM DiaryArt WHERE id=?', [i])[0][0]
def go(d, until, s=60):
    t = time.time()
    while time.time() - t < s:
        d.tick(); time.sleep(.05)
        if until(): break
    while d.busy: time.sleep(.02)

check('交接单在允许名单里', check_tables('SELECT id FROM DiaryArt') is None)
try:
    check_tables('SELECT id FROM DiaryEntry'); check('不许直接读日记表', False)
except PermissionError:
    check('不许直接读日记表', True)

# 1 正常一篇
d = make(); add('a1'); go(d, lambda: row('a1')['status'] in ('done', 'failed')); r = row('a1'); im = json.loads(r['images'])
check('画好了，五张图都交了', r['status'] == 'done' and [x['name'] for x in im] == ['page.jpg', 'p1.jpg', 'p2.jpg', 'p3.jpg', 'p4.jpg'] and set(site.files) == {x['name'] for x in im}, (r['error'], logs[-3:]))
check('每格带旁白，尺寸写对', im[1]['caption'] == '第1格' and all(Image.open(io.BytesIO(site.files[x['name']])).size == (x['w'], x['h']) for x in im) and (im[1]['w'], im[1]['h']) == (1200, 900))
check('整页裁掉了下面的空白', 1300 < im[0]['h'] < 1700, im[0]['h'])
check('从画好这一刻算一周', abs(r['frameUntil'] - time.time() - 7 * 86400) < 60)
check('每格只画一次', anime.n == 4)
check('不认识的人不进画图要求', all('路人' not in json.dumps(p, ensure_ascii=False) for p in anime.parts))
check('画图只给画面描述，不给日记正文', all('下楼打球' not in json.dumps(p, ensure_ascii=False) for p in anime.parts))
check('日志里没有标题和正文', not any('打球' in str(x) for x in logs))
check('只带网站的钥匙', site.auth == {'Bearer K'})
p1 = Image.open(io.BytesIO(site.files['p1.jpg'])).convert('RGB')
check('气泡画进图里，没有超出画面', any(p1.getpixel((x, 90))[2] > 250 for x in range(700, 1190, 5)) and p1.getpixel((1198, 90))[2] < 250)

# 2 有画错的只重画那一格；分镜回了乱话会重写
anime.n = 0; plan.bad = ['', 'one person is missing', '', '']; plan.junk = 1
add('a2'); go(d, lambda: row('a2')['status'] in ('done', 'failed'))
check('画错的那格重画一次', row('a2')['status'] == 'done' and anime.n == 5 and 'one person is missing' in anime.parts[-1][0]['text'], (anime.n, row('a2')['error']))

# 3 有一格画失败 → 写明失败；再试一次只补没画的
anime.n = 0; anime.fail = 1; add('a3'); go(d, lambda: row('a3')['status'] in ('done', 'failed'))
check('失败写明原因', row('a3')['status'] == 'failed' and row('a3')['error'] == '画不出来', row('a3')['error'])
db.q("UPDATE DiaryArt SET status='queued' WHERE id='a3'", []); go(d, lambda: row('a3')['status'] in ('done',))
check('再试只补没画好的（四格加失败的一次，共 5 次）', row('a3')['status'] == 'done' and anime.n == 5, anime.n)

# 4 没连公司网络、网站没回应：继续排队，不花钱、不算失败
reach[0] = '连不上 Compass'; n = anime.n; add('a4'); go(d, lambda: row('a4')['error'], 5)
check('没连公司网络：等着，不画', row('a4')['status'] == 'queued' and '连上后自动接着画' in row('a4')['error'] and anime.n == n)
d.tick(); check('两分钟内不反复试', not d.busy)
reach[0] = ''; site.down = True; d.wait.clear(); go(d, lambda: '网站' in (row('a4')['error'] or ''), 40)
check('网站没回应：画好的留着', row('a4')['status'] == 'queued' and anime.n == n + 4)
site.down = False; d.wait.clear(); go(d, lambda: row('a4')['status'] == 'done')
check('连上后直接交，不重画', row('a4')['status'] == 'done' and anime.n == n + 4 and row('a4')['error'] is None)

# 5 重启接着做；删了、重画了就停
db.q("UPDATE DiaryArt SET status='drawing' WHERE id='a4'", []); d2 = make(); d2.resume(); n = anime.n; go(d2, lambda: row('a4')['status'] == 'done')
check('重启后接着做，不重画', row('a4')['status'] == 'done' and anime.n == n)
site.code = 410; add('a5'); go(d, lambda: any('重画' in str(x) for x in logs[-2:])); check('网站说不要了就停，不写失败', row('a5')['status'] == 'drawing'); site.code = 200
db.q("DELETE FROM DiaryArt WHERE id='a5'", [])

# 6 视频：交一次、等、做好了转格式再交
db.q("UPDATE DiaryArt SET videoStatus='queued', frameUntil=1 WHERE id='a1'", []); go(d, lambda: row('a1')['videoStatus'] == 'making')
s = muse.sent[0]; check('第一格当首帧，15 秒，提示词里没有名字', len(muse.sent) == 1 and s[2]['duration'] == 15 and len(s[5]) == 1 and '王珂' not in s[3] and 'she runs' in s[3])
d.wait.clear(); go(d, lambda: False, .5); check('没做好就等，不重复提交', row('a1')['videoStatus'] == 'making' and len(muse.sent) == 1)
muse.state = dict(status='done', video_url='u'); d.wait.clear(); go(d, lambda: row('a1')['videoStatus'] == 'done'); r = row('a1')
f = td / 'got.mp4'; f.write_bytes(site.files['video.mp4'])
info = subprocess.run([ffmpeg_bin(), '-hide_banner', '-i', str(f)], capture_output=True, text=True).stderr
check('视频交了，相框能放（h264 main yuv420p），重新算一周', r['videoStatus'] == 'done' and r['videoKey'].endswith('video.mp4') and 'h264 (Main)' in info and 'yuv420p' in info and r['frameUntil'] > time.time(), info[-300:])
muse.state = dict(status='failed', error='额度没了'); db.q("UPDATE DiaryArt SET videoStatus='queued', museId=NULL WHERE id='a2'", []); go(d, lambda: row('a2')['videoStatus'] == 'making'); d.wait.clear(); go(d, lambda: row('a2')['videoStatus'] == 'failed')
check('视频没做成：漫画照样在', row('a2')['videoStatus'] == 'failed' and row('a2')['videoError'] == '额度没了' and row('a2')['status'] == 'done')

# 7 存到素材库：进写日记的人自己的「成品」
db.q("UPDATE DiaryArt SET saveStatus='queued' WHERE id='a1'", []); go(d, lambda: row('a1')['saveStatus'] in ('saved', 'failed'))
a = db.q("SELECT kind, name, status, owner FROM MyVideoAsset ORDER BY kind", [])[0]
check('图和视频进了本人的素材库', row('a1')['saveStatus'] == 'saved' and [(x['kind'], x['status'], x['owner']) for x in a] == [('image', 'ready', 'u1'), ('video', 'ready', 'u1')], (row('a1')['saveError'], a))

# 8 主人说「不要」：这台 Mac 上的底稿也删，别的不动
had = [x.name for x in (td / 'out' / 'diary').iterdir()]
(td / 'out' / 'diary' / 'a10-1').mkdir()
db.q("UPDATE DiaryArt SET status='declined', rev=rev+1, body='', title='' WHERE id='a1'", []); n = anime.n; d.tick(); time.sleep(.3)
left = [x.name for x in (td / 'out' / 'diary').iterdir()]
check('说不要：底稿删了，别篇的还在，也不再画', any(x.startswith('a1-') for x in had) and not any(x.startswith('a1-') for x in left) and 'a10-1' in left and any(x.startswith('a2-') for x in left) and anime.n == n, (had, left))
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

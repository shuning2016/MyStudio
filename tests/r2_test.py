"""云端存储换成 Cloudflare R2（2026-12-19：Vercel Blob 超额度被停用）。离线测试，不连网。"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'api'), str(ROOT)]
import requests
from _mvqueue import R2, store_from_env, R2_ENV

fails = []
def check(name, ok, info=''):
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  {info}')); ok or fails.append(name)

PUB = 'https://pub-test.r2.dev'
s = R2('acct', 'KID', 'SECRET', 'mystudio', PUB + '/')
k = s.key_for('myvideo/out/20261219-143820-a601a7_plate_L1_v1.jpg')
check('成片/分镜图按任务号分目录', k.startswith('out/20261219-143820-a601a7/20261219-143820-a601a7_plate_L1_v1-') and k.endswith('.jpg'), k)
check('成片文件名带随机后缀（每次不同）', k != s.key_for('myvideo/out/20261219-143820-a601a7_plate_L1_v1.jpg'))
check('认不出任务号的放 out/misc/', s.key_for('myvideo/out/x.mp4').startswith('out/misc/x-'))
a1, a2 = s.key_for('myvideo/lib/u1/abc.mp4'), s.key_for('myvideo/lib/u1/abc.mp4')
check('素材按用户分目录、同一素材同一地址（覆盖不堆积）', a1 == a2 and a1.startswith('lib/u1/abc-') and len(a1.split('-')[-1]) == 16 + 4, a1)
check('素材指纹由密钥派生（换密钥地址就变，外人猜不到）', R2('a', 'K', 'OTHER', 'b', PUB).key_for('myvideo/lib/u1/abc.mp4') != a1)
check('上传分块放 parts/（桶规则 1 天删）', s.key_for('myvideo/lib/0f0f.part').startswith('parts/'))
check('照片请求放 req/，参考视频放 ref/', s.key_for('myvideo/req/j1.json').startswith('req/j1-') and s.key_for('myvideo/ref/u.mp4').startswith('ref/u-'))

calls = []
class R:
    status_code = 200
    def raise_for_status(self): pass
real_put, real_del = requests.put, requests.delete
requests.put = lambda url, headers=None, data=None, timeout=None: calls.append(('PUT', url, headers, data)) or R()
requests.delete = lambda url, headers=None, timeout=None: calls.append(('DELETE', url, headers, None)) or R()
u = s.put('myvideo/req/鸭川 a.json', b'{}', 'application/json')
m, url, h, data = calls[-1]
check('上传走 S3 接口、带签名', m == 'PUT' and url.startswith('https://acct.r2.cloudflarestorage.com/mystudio/req/') and h['authorization'].startswith('AWS4-HMAC-SHA256 Credential=KID/')
      and 'host;x-amz-content-sha256;x-amz-date' in h['authorization'] and h['content-type'] == 'application/json', str(h)[:200])
check('返回公开链接（中文、空格做了编码）', u.startswith(PUB + '/req/') and ' ' not in u and '鸭' not in u, u)
check('公开链接能反查回键', s.key_of(u) is not None and s.key_of(u).startswith('req/鸭川 a-'), s.key_of(u))
calls.clear(); s.delete([u, 'https://x.public.blob.vercel-storage.com/myvideo/out/a.mp4', 'local:x', PUB + '/../etc'])
check('只删自己桶里的；旧 Vercel 链接、local:、路径穿越都不碰', len(calls) == 1 and calls[0][0] == 'DELETE', str(calls))
requests.put, requests.delete = real_put, real_del

env = {k: 'v' for k in R2_ENV}
check('配置齐全才启用', store_from_env(env) is not None and store_from_env(dict(env, R2_BUCKET='')) is None)

os.environ['R2_PUBLIC_URL'] = PUB
import _library as lib
check('分块链接：只认自己桶的 parts/', lib.part_url_ok(PUB + '/parts/0a1b2c.part') and not lib.part_url_ok(PUB + '/out/x/0a.part')
      and not lib.part_url_ok('https://evil.com/parts/0a.part') and not lib.part_url_ok(PUB + '/parts/../x.part')
      and not lib.part_url_ok('https://x.public.blob.vercel-storage.com/myvideo/lib/a.part'))
check('素材链接长期有效（不再 1 天过期）', lib.OPEN_TTL_S > 365 * 86400)

os.environ.update({k: 'v' for k in R2_ENV}, TURSO_DATABASE_URL='x', TURSO_AUTH_TOKEN='x')
os.environ.pop('BLOB_READ_WRITE_TOKEN', None)
import _auth
check('网页端不再需要 Vercel Blob 配置', _auth.configured())

# 素材库：发布到 lib/<用户>/，原件换了或彻底删除时删云端副本
import tempfile
from _mvqueue import LocalDB
from maclib import MacLibrary
class Store:
    def __init__(self): self.puts, self.dels = [], []
    def put(self, p, d, ct, ttl_days=None): self.puts.append(p); return PUB + '/lib/' + p.split('/', 2)[2]
    def delete(self, urls): self.dels += list(urls)
tmp = Path(tempfile.mkdtemp()); db = LocalDB(':memory:'); st = Store()
ml = MacLibrary(db, tmp, lambda u: b'', blob=st, log=lambda *a: None)
(tmp / 'abcdef0123456789.jpg').write_bytes(b'x')
db.q("INSERT INTO MyVideoAsset (id, folder, kind, name, ext, status, owner, todo, created, updated) VALUES ('abcdef0123456789', NULL, 'image', 'n', 'jpg', 'ready', 'u7', '{}', 0, 0)")
a = db.q("SELECT * FROM MyVideoAsset WHERE id='abcdef0123456789'")[0][0]
ml._op_publish(a, {}, '{}')
a = db.q("SELECT * FROM MyVideoAsset WHERE id='abcdef0123456789'")[0][0]
check('素材发布到 lib/<用户>/', st.puts == ['myvideo/lib/u7/abcdef0123456789.jpg'] and a['url'] and a['url_exp'] > time.time() + 365 * 86400, str(st.puts))
db.q("UPDATE MyVideoAsset SET deleted=1 WHERE id='abcdef0123456789'"); a = db.q("SELECT * FROM MyVideoAsset WHERE id='abcdef0123456789'")[0][0]
ml._op_purge(a, {}, '{}')
check('彻底删除时云端副本一起删', st.dels == [a['url']] and not (tmp / 'abcdef0123456789.jpg').exists())

print(f'\n{"全部通过" if not fails else "失败 " + str(len(fails))}')
sys.exit(1 if fails else 0)

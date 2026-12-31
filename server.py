"""MyAIS Studio 本机服务：python3 server.py  →  http://127.0.0.1:8790/
- 只监听 127.0.0.1；Compass 密钥只在本机读取，不下发给浏览器，也不进仓库、不上 Vercel。
- 需要两个环境变量（或写进本机的 .env.local，已 gitignore）：
    COMPASS_BASE_URL   Compass API 地址（含 /v1）
    COMPASS_AUTH_TOKEN Compass 密钥
  也可以用 COMPASS_ENV_FILE 指向一个含 COMPASS_AUTH_TOKEN= 的文件。
- 支持的视频工具：Seedance 2.5 / 可灵 V4 / Veo 3.1 / Muse Video 2。
- 本机页面提交的任务和手机任务走同一套代码（plan → 分镜确认 → worker/pipeline），存储是 jobs/local.db。
- 防重复扣费：每段提交前落盘、拿到 id 立刻落盘；确认用条件更新只受理一次；失败不自动重试；重启接着轮询。
"""
import base64, http.server, json, os, re, subprocess, sys, threading, time, uuid
from pathlib import Path
from urllib.parse import urlparse
import requests
import mimetypes
mimetypes.add_type('application/manifest+json', '.webmanifest')

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'api'))
from _core import TOOLS, estimate  # noqa: E402

JOBS = ROOT / 'jobs'
OUTS = ROOT / 'outputs'
JOBS.mkdir(exist_ok=True); OUTS.mkdir(exist_ok=True)


def _load_env():
    env = {}
    def read(f):
        if f and Path(f).exists():
            for l in Path(f).read_text().splitlines():
                if '=' in l and not l.lstrip().startswith('#'):
                    k, v = l.split('=', 1); env.setdefault(k.strip(), v.strip().strip('"\''))
    read(ROOT / '.env.local')
    # .env.local 里可以只写 COMPASS_ENV_FILE 指向已有的密钥文件，避免把密钥再复制一份
    read(os.environ.get('COMPASS_ENV_FILE') or (Path(env['COMPASS_ENV_FILE']).expanduser() if env.get('COMPASS_ENV_FILE') else None))
    env.update({k: v for k, v in os.environ.items() if k.startswith('COMPASS_')})
    return env


_ENV = _load_env()

def _relay_env():
    """方案 B2 取件员要的配置：R2 凭据在 .env.local；Turso 只从 Fuofuo 的配置文件取这两项。"""
    from _mvqueue import R2_ENV
    env = {k: _ENV[k] for k in R2_ENV if _ENV.get(k)}
    f = _ENV.get('FUOFUO_ENV_FILE')
    if f and Path(f).exists():
        for l in Path(f).read_text().splitlines():
            if l.startswith(('TURSO_DATABASE_URL=', 'TURSO_AUTH_TOKEN=')):
                k, v = l.split('=', 1); env[k] = v.strip().strip('"\'')
    return env


def _claude_key():
    """个人 Anthropic 密钥（看图、分镜、导演提示词用）：只从 CLAUDE_ENV_FILE 指向的文件取这一项，
    不读进程环境变量，免得误用终端或 Claude Code 会话里的其他账号。"""
    f = _ENV.get('CLAUDE_ENV_FILE')
    if f and Path(f).expanduser().exists():
        for l in Path(f).expanduser().read_text().splitlines():
            if l.startswith('ANTHROPIC_API_KEY='):
                return l.split('=', 1)[1].strip().strip('"\'').replace('\\n', '').strip()
    return ''


CLAUDE_KEY = _claude_key()
# 默认用 Shuning 自己的 Claude 订阅（PC_16 → CC；Shuning 12-19 说 PC_26 暂时不用。要加回来在 .env.local 写 MYSTUDIO_CLAUDE_ACCOUNTS=pro,pro2,work）；.env.local 里写 MYSTUDIO_CLAUDE=api 才改回个人 API 密钥
# 写动作提示词和成片复核先用个人 Codex（PX）；MYSTUDIO_CODEX=off 关掉、全部走 Claude
CODEX_HOME = '' if _ENV.get('MYSTUDIO_CODEX') == 'off' else os.path.expanduser(_ENV.get('MYSTUDIO_CODEX_HOME') or '~/.codex-personal')
CLAUDE_ACCOUNTS = () if _ENV.get('MYSTUDIO_CLAUDE') == 'api' else tuple(x for x in (_ENV.get('MYSTUDIO_CLAUDE_ACCOUNTS') or 'pro,work').split(',') if x.strip())
# 画图先用 Shuning 自己的 Gemini 账号（官方命令行 agy，2026-12-31）；.env.local 写 MYSTUDIO_GEMINI=off 关掉、全部走 Compass
from gemini_account import AGY, GeminiAccount  # noqa: E402
GEMINI = GeminiAccount(state=JOBS / 'gemini_rest.json', log=lambda *a: print(time.strftime('%H:%M:%S'), '[Gemini]', *a, flush=True)) if _ENV.get('MYSTUDIO_GEMINI') != 'off' and Path(AGY).exists() else None
RELAY_ENV = _relay_env()
if _ENV.get('INTERNAL_HOST_SUFFIXES'):
    os.environ.setdefault('INTERNAL_HOST_SUFFIXES', _ENV['INTERNAL_HOST_SUFFIXES'])
MEDIA = Path(os.environ.get('MEDIA_DIR') or _ENV.get('MEDIA_DIR') or ROOT / 'media').resolve()   # 本机历史视频（不进仓库）
TOKEN = _ENV.get('COMPASS_AUTH_TOKEN', '')
BASE = _ENV.get('COMPASS_BASE_URL', '').rstrip('/')
H = {'Authorization': 'Bearer ' + TOKEN}
MAX_JOB_USD = float(os.environ.get('MAX_JOB_USD', '30'))   # 单次生成预估上限，超过拒绝
LOCK = threading.Lock()


from _compass import submit as compass_submit, check as compass_check  # noqa: E402  与 Vercel 共用


# 本机版与手机版走同一套代码（api/plan.py → worker.py → pipeline.py），只是存储换成本地 SQLite + 本地文件
from _mvqueue import LocalDB, LocalBlob, job_row_to_dict  # noqa: E402
LOCAL_DB = LocalDB(JOBS / 'local.db')
LOCAL_BLOB = LocalBlob(JOBS / 'req', OUTS)


def worker_http(u):
    from worker import http_bytes
    return http_bytes(u)


def local_get(u):
    return LOCAL_BLOB.get(u) if u.startswith('local:') else worker_http(u)


def local_job(jid):
    from _job import read_job
    j = read_job(LOCAL_DB, jid)
    if j:
        j['worker_online'] = bool(TOKEN and BASE)
    return j


def local_note():
    from _mvqueue import worker_age, worker_note
    a = worker_note(LOCAL_DB) if TOKEN and BASE and worker_age(LOCAL_DB) is not None else ''
    return '；'.join(x for x in (a, MUSE_SEEN['note']) if x)   # Muse 的交接表在云端：巡查线程每 15 秒算一次，这里不连网


def local_wake():
    return MUSE_SEEN['wake']


MUSE_SEEN = {'note': '', 'wake': None}


def local_jobs(n=20):
    rows, _ = LOCAL_DB.q("SELECT id, created, updated, status, prompt, params, tasks, error FROM MyVideoJob WHERE status != 'deleted' ORDER BY created DESC LIMIT ?", [n])
    return [job_row_to_dict(r) for r in rows]


# ---------------- 素材库：手机和本机共用一份（目录在 Turso，原文件在这台 Mac 的 library/） ----------------
import _library as lib  # noqa: E402
from maclib import MacLibrary, mime  # noqa: E402
from segredo import share_with  # noqa: E402
from _mvqueue import turso_from_env, store_from_env  # noqa: E402
RELAY_DB = turso_from_env(RELAY_ENV)
RELAY_BLOB = store_from_env(RELAY_ENV)   # Cloudflare R2（mystudio 桶）
LIB_DB = RELAY_DB or LOCAL_DB
# 素材库按人分开（fuofuo.com 账号）。本机页面只有 Mac 主人自己用：LOCAL_OWNER 写在 .env.local（Shuning 的 fuofuo 用户 id）
LOCAL_OWNER = _ENV.get('LOCAL_OWNER') or 'local'


def my_lib():
    from _owner import Owned
    return Owned(LIB_DB, LOCAL_OWNER)


def _lib_job(where, jid):
    from _job import read_job
    db = LOCAL_DB if where == 'local' else RELAY_DB
    return read_job(db, jid) if db else None


def _lib_drop(urls):
    LOCAL_BLOB.delete([u for u in urls if u.startswith('local:')])
    if RELAY_BLOB:
        RELAY_BLOB.delete([u for u in urls if not u.startswith('local:')])


from _museapp import Bridge  # noqa: E402
MUSE = Bridge(RELAY_DB, RELAY_BLOB)   # 自己的 Muse 账号：本机和手机提交的都交给云端的交接表，Muse 只能从公网来取


def muse_watch():
    """每 15 秒：校验 Muse 交回的文件（三条路各一遍）、收 Mac 收件夹、记「额度恢复该叫醒了」。叫醒邮件的收件地址从 .env.local 写进库（不进仓库）。"""
    from _museapp import save_mail_cfg
    try:
        save_mail_cfg(RELAY_DB, _ENV.get('MUSE_MAIL', ''))
    except Exception as e:
        print('Muse 收件地址没写进库：', type(e).__name__, flush=True)
    from musewake import Waker   # 叫醒邮件自动发（只发给 Muse Mail；Shuning 12-22 定）
    waker = Waker(RELAY_DB, _ENV, log=lambda *a: print(time.strftime('%H:%M:%S'), '[Muse]', *a, flush=True))
    print('Muse 叫醒邮件：' + ('自动发' if waker.on else '没配发信（MUSE_SENDER / MUSE_SENDER_PASSWORD），只能在页面上手动发'), flush=True)
    while True:
        try:
            MUSE.watch()
            waker.tick()
            from _mvqueue import muse_note, muse_wake
            MUSE_SEEN.update(note=muse_note(RELAY_DB), wake=muse_wake(RELAY_DB))
        except Exception as e:
            print(time.strftime('%H:%M:%S'), '[Muse]', type(e).__name__, str(e)[:160], flush=True)
        time.sleep(15)

LIBRARY = MacLibrary(LIB_DB, ROOT / 'library', local_get, blob=RELAY_BLOB, find_job=_lib_job, drop=_lib_drop,
                     log=lambda *a: print(time.strftime('%H:%M:%S'), '[素材库]', *a, flush=True))


def diary_start(w):
    """日记变漫画（diary.py）。.env.local 里有 DIARY_MAC_KEY 才开。"""
    key = _ENV.get('DIARY_MAC_KEY', '')
    if not key:
        return print('日记变漫画没开：.env.local 里没有 DIARY_MAC_KEY', flush=True)
    from diary import Diary
    from _owner import Owned
    say = lambda *a: print(time.strftime('%H:%M:%S'), '[日记]', *a, flush=True)
    d = Diary(RELAY_DB, LIBRARY, w.anime, MUSE, _ENV.get('DIARY_SITE') or 'https://family.fuofuo.com', key, OUTS,
              lambda who: Owned(LIB_DB, who or LOCAL_OWNER), log=say, reach=w.compass_reach,
              planner=planner.Planner(BASE, TOKEN, log=say, accounts=tuple(a for a in CLAUDE_ACCOUNTS if a != 'work')))   # 日记是私事：不走公司席位
    threading.Thread(target=d.loop, daemon=True).start()
    print('日记变漫画已启动', flush=True)
    return d


# ---------------- HTTP ----------------
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(ROOT), **k)

    def log_message(self, fmt, *a):
        if '/api/' in str(a[0] if a else ''):
            sys.stderr.write('%s %s\n' % (time.strftime('%H:%M:%S'), fmt % a))

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/':
            self.send_response(302); self.send_header('Location', '/simple.html'); self.end_headers(); return
        if path == '/api/tools':
            return self._json(200, {'mode': 'local' if TOKEN and BASE else 'nokey', 'tools': TOOLS, 'user': {'name': '本机', 'username': 'local'}, 'note': local_note(), 'muse_wake': local_wake()})
        if path == '/api/jobs':
            return self._json(200, local_jobs())
        if path == '/api/job' or re.fullmatch(r'/api/jobs/[\w-]+', path):
            from urllib.parse import parse_qs
            jid = parse_qs(urlparse(self.path).query).get('id', [''])[0] if path == '/api/job' else path.rsplit('/', 1)[1]
            j = local_job(jid)
            return self._json(200 if j else 404, j or {'error': '找不到这个任务'})
        if path == '/api/library':
            from urllib.parse import parse_qs
            return self._lib(lambda: lib.handle_get(my_lib(), parse_qs(urlparse(self.path).query)))
        if path == '/api/lessons':
            from lessons import handle as lessons_handle
            return self._lib(lambda: lessons_handle(LIB_DB))
        if path == '/api/anime':
            from urllib.parse import parse_qs
            import _anime
            return self._lib(lambda: _anime.cast_view(my_lib(), parse_qs(urlparse(self.path).query).get('style', ['C'])[0]))
        if path == '/api/library/file':
            from urllib.parse import parse_qs
            try:
                a = lib.get_asset(my_lib(), parse_qs(urlparse(self.path).query).get('id', [''])[0], alive=False)
                f = LIBRARY.path(a)
            except (LookupError, ValueError):
                self.send_error(404); return
            return self._send_range(f, mime(a['ext']))
        # 只开放页面、示例图和视频；脚本、任务记录（含照片）、密钥文件一律不对外
        ok = (re.fullmatch(r'/[\w-]+\.html', path) or re.fullmatch(r'/samples/[\w-]+\.svg', path)
              or path in ('/manifest.webmanifest', '/sw.js', '/pwa.js', '/lib.js', '/lib.css') or re.fullmatch(r'/icons/[\w-]+\.(png|svg)', path)
              or re.fullmatch(r'/(outputs|media)/[\w.-]+\.(mp4|jpg)', path))
        if '..' in path or not ok:
            self.send_error(404); return
        if path.endswith('.mp4'):
            return self._range_file(path)
        return super().do_GET()

    def _range_file(self, path):
        base = MEDIA if path.startswith('/media/') else ROOT
        f = (base / path.split('/', 2)[2]).resolve() if path.startswith('/media/') else (ROOT / path.lstrip('/')).resolve()
        if base not in f.parents:
            self.send_error(404); return
        self._send_range(f, 'video/mp4')

    def _lib(self, fn):
        try:
            return self._json(200, fn())
        except LookupError as e:
            return self._json(404, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            return self._json(400, {'error': str(e)})
        except requests.RequestException:
            return self._json(503, {'error': '连不上素材库（网络问题），请稍后再试'})

    def _send_range(self, f, ctype):
        if not f.exists():
            self.send_error(404); return
        size = f.stat().st_size; rng = self.headers.get('Range')
        start, end = 0, size - 1
        if rng and (m := re.match(r'bytes=(\d*)-(\d*)', rng)):
            if m.group(1): start = int(m.group(1))
            if m.group(2): end = min(int(m.group(2)), size - 1)
            self.send_response(206); self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        else:
            self.send_response(200)
        self.send_header('Content-Type', ctype); self.send_header('Accept-Ranges', 'bytes'); self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(end - start + 1)); self.end_headers()
        with open(f, 'rb') as fh:
            fh.seek(start); left = end - start + 1
            try:
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk: break
                    self.wfile.write(chunk); left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_POST(self):
        path = urlparse(self.path).path
        n = int(self.headers.get('Content-Length', 0))
        origin = self.headers.get('Origin')
        if origin and urlparse(origin).hostname not in ('127.0.0.1', 'localhost'):   # 别的网站不能借浏览器操作本机服务
            return self._json(403, {'error': '不允许的来源'})
        if path == '/api/library' and self.headers.get('Content-Type', '').startswith('application/octet-stream'):
            if n > lib.PART_MAX:
                return self._json(413, {'error': '单块超过 4MB'})
            data = self.rfile.read(n)
            return self._lib(lambda: lib.put_part(LOCAL_BLOB, data))
        if n > 200 * 1024 * 1024:
            return self._json(413, {'error': '上传太大'})
        try:
            req = json.loads(self.rfile.read(n) or b'{}')
        except Exception:
            return self._json(400, {'error': '请求格式错误'})
        if path == '/api/library':
            return self._lib(lambda: lib.handle_post(my_lib(), req, local=True, find_job=lambda j: _lib_job('local', j)))
        if path == '/api/lessons':
            from lessons import handle as lessons_handle
            return self._lib(lambda: lessons_handle(LIB_DB, req))
        try:
            if path == '/api/estimate':
                return self._json(200, estimate(req, MAX_JOB_USD))
            if path in ('/api/plan', '/api/confirm', '/api/generate', '/api/anime') and not (TOKEN and BASE):
                raise ValueError('本机还没配置 Compass：设置 COMPASS_BASE_URL 和 COMPASS_AUTH_TOKEN 后重启')
            if path == '/api/plan':
                from _plan import new_plan_job
                return self._json(200, new_plan_job(req, LOCAL_DB, LOCAL_BLOB, MAX_JOB_USD, lib_db=my_lib()))
            if path == '/api/confirm':
                from _confirm import handle
                try:
                    return self._json(200, handle(LOCAL_DB, req, MAX_JOB_USD, my_lib()))
                except LookupError as e:
                    return self._json(404, {'error': str(e)})
                except PermissionError as e:
                    return self._json(409, {'error': str(e)})
            if path == '/api/anime':
                import _anime
                try:
                    return self._json(200, _anime.handle_post(req, LOCAL_DB, my_lib(), MAX_JOB_USD))
                except LookupError as e:
                    return self._json(404, {'error': str(e)})
                except PermissionError as e:
                    return self._json(409, {'error': str(e)})
            if path == '/api/jobs':
                from _jobs import handle_post as jobs_post
                try:
                    return self._json(200, jobs_post(LOCAL_DB, req))
                except LookupError as e:
                    return self._json(404, {'error': str(e)})
                except PermissionError as e:
                    return self._json(409, {'error': str(e)})
            if path == '/api/redo':
                import _redo
                from _job import read_job
                try:
                    return self._json(200, _redo.request(LOCAL_DB, str(req.get('id') or ''), req, MAX_JOB_USD, read_job))
                except LookupError as e:
                    return self._json(404, {'error': str(e)})
                except PermissionError as e:
                    return self._json(409, {'error': str(e)})
            if path == '/api/generate':
                from _enqueue import enqueue
                return self._json(200, enqueue(req, LOCAL_DB, LOCAL_BLOB))
        except (ValueError, KeyError, TypeError, LookupError) as e:
            return self._json(400, {'error': str(e)})
        self._json(404, {'error': 'unknown endpoint'})


if __name__ == '__main__':
    port = int(os.environ.get('PORT', '8790'))
    import worker, planner, pipeline
    pipeline.limit_ffmpeg(threads=4)   # 出片的 ffmpeg 每个最多 4 线程、低优先级：不把 Mac 占满（2026-12-22）
    threading.Thread(target=LIBRARY.loop, daemon=True).start()
    if RELAY_DB and RELAY_BLOB:
        os.makedirs(os.path.expanduser('~/Movies/MyStudio-Muse'), exist_ok=True)
        threading.Thread(target=muse_watch, daemon=True).start()
    if TOKEN and BASE:   # 本机版的取件员：处理本机页面提交的任务
        lw = worker.Worker(LOCAL_DB, LOCAL_BLOB, BASE, TOKEN, OUTS, claude_key=CLAUDE_KEY, claude_accounts=CLAUDE_ACCOUNTS, codex=CODEX_HOME, library=LIBRARY, http_get=local_get, muse=MUSE, account=GEMINI, me=LOCAL_OWNER,
                           share=(share_with(RELAY_BLOB) if RELAY_BLOB else None), unshare=lambda u: RELAY_BLOB and RELAY_BLOB.delete([u]), poll_s=2,
                           log=lambda *a: print(time.strftime('%H:%M:%S'), '[本机]', *a, flush=True))
        lw.lessons = LIB_DB   # 经验库和素材库放同一个库：本机和取件员共用一份
        threading.Thread(target=lw.loop, daemon=True).start()
    if os.environ.get('MYVIDEO_WORKER', '1') != '0':
        w = worker.from_env(RELAY_ENV, BASE, TOKEN, OUTS, claude_key=CLAUDE_KEY, claude_accounts=CLAUDE_ACCOUNTS, codex=CODEX_HOME, library=LIBRARY, muse=MUSE, account=GEMINI, me=LOCAL_OWNER, log=lambda *a: print(time.strftime('%H:%M:%S'), '[取件员]', *a, flush=True))
        if w:
            w.lessons = LIB_DB
            threading.Thread(target=w.loop, daemon=True).start()
            print('取件员已启动：手机在 myvideo.fuofuo.com 提交的任务会由这台 Mac 处理', flush=True)
            diary_start(w)
        else:
            print('取件员未启动：缺少 Turso / R2 配置', flush=True)
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f'MyAIS Studio: http://127.0.0.1:{port}/  （单次上限 ${MAX_JOB_USD}；Compass {"已配置" if TOKEN and BASE else "未配置，只能预览"}；Claude {"用订阅 " + "、".join(planner.ACCOUNTS.get(a, a) for a in CLAUDE_ACCOUNTS) if CLAUDE_ACCOUNTS else "用个人 API 密钥" if CLAUDE_KEY else "未配置，不能写分镜"}；提示词和复核 {"先用 PX" if CODEX_HOME else "只用 Claude"}）', flush=True)
    srv.serve_forever()

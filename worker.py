"""Mac 端取件员（方案 B2）：从 Turso 队列取手机提交的任务，用本机能访问的 Compass 提交、查询，结果写回队列。
由 server.py 自动启动（配置了 TURSO_* 与 R2_* 时），也可单独运行：python3 worker.py

防扣费规则（与本机版一致）：
- 抢任务用条件更新（status 仍为 queued 才改成 claimed），同一任务只会被处理一次。
- 生成按段进行（见 pipeline.py）：每段提交前先写 submitting，拿到任务 ID 立刻写回；提交失败不重试。
- 重启时：有任务 ID 的段继续查询；停在 submitting 且没有 ID 的标成 unknown，不重新提交。
- 照片从云端取走后立即删除云端那份；Mac 本地缓存到任务结束（重启后还能接着提交后面的段），结束即删。
"""
import base64, json, os, re, shutil, subprocess, sys, threading, time, traceback
import requests
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'api'))
from _compass import submit as compass_submit, check as compass_check  # noqa: E402
from pipeline import Pipeline, blob_publisher, TASK_FINAL  # noqa: E402
import _lessons  # noqa: E402
import _hero  # noqa: E402
import heroes  # noqa: E402
import _qc  # noqa: E402
from planner import Planner, PlanError  # noqa: E402
from _core import confirm_plan, TOOLS  # noqa: E402
import _redo  # noqa: E402
import _stop  # noqa: E402

FINAL = ('done', 'failed', 'unknown')
SEG_KEEP_DAYS = 30


def http_bytes(u):
    import requests
    r = requests.get(u, timeout=600)
    r.raise_for_status()   # 链接过期时返回的是错误页，不能当成视频存下来
    return r.content


class Stopped(BaseException):
    """用户点了停止（api/_stop.py 改了 stops）：这条线程马上退出。用 BaseException，免得被沿途的 except Exception 当成普通错误接着做。"""


class Worker:
    def __init__(self, db, blob, base, token, outdir, http_get=None, submit=compass_submit, check=compass_check,
                 poll_s=5, check_s=15, log=print, planner=None, max_usd=None, retry_s=5,
                 claude_key='', library=None, share=None, unshare=None, claude_accounts=(), codex='', muse=None, account=None, me=''):
        self.share, self.unshare = share, unshare   # 把原片临时传到公网给 Seedance 编辑用
        self.library = library   # maclib.MacLibrary：取素材库里的照片、音乐、skill
        self.retry_s = retry_s
        self.db, self.blob, self.base, self.token = db, blob, base, token
        self.out = Path(outdir); self.out.mkdir(exist_ok=True)
        self.get = http_get or http_bytes
        # 工具是 museapp（自己的 Muse 账号）时不走 Compass，交给 Muse 交接表（见 api/_museapp.py）
        from _museapp import Bridge, TOOL as MUSEAPP
        self.muse = muse or Bridge(None, None)
        self.submit = lambda b, k, task, *a: (self.muse.submit if task.get('tool') == MUSEAPP else submit)(b, k, task, *a)
        self.check = lambda b, k, tool, tid: (self.muse.check if tool == MUSEAPP else check)(b, k, tool, tid)
        self.poll_s, self.check_s, self.log = poll_s, check_s, log
        self.active = set(); self.lock = threading.Lock(); self.last_beat = 0
        self.planner = planner or Planner(base, token, log=log, claude_key=claude_key, accounts=claude_accounts, codex=codex)
        self.max_usd = max_usd or float(os.environ.get('MAX_JOB_USD', '30'))
        self.pipe = Pipeline(base=base, token=token, submit=self.submit, check=self.check, get=self.get, outdir=self.out,
                             publish=blob_publisher(blob, log), log=log, check_s=check_s,
                             make_music=self.make_music, scout=self.scout_check, scout_fix=self.scout_fix, chain=self.chain_frame)
        self.scout_ctx = {}   # 任务号 → 正在生成的任务（试拍检查要用想法、分镜、照片）
        self.blob_err = ''
        self.lessons = None   # 经验库所在的库（server.py 设置；None = 不记不用）
        self.watch_health = False; self.health_at = 0; self.pinged = False   # loop() 里才开：测试不联网
        self.check_compass = False   # 同上：要用 Compass 的那一步开始前查一次能不能连上
        self.wait_compass = {}   # 因为连不上 Compass 退回排队的生成任务 → 退回的时间；隔 2 分钟再试
        from animator import Anime
        self.anime = Anime(self.planner, library, base, token, self.out, self._publish_image, log=log, retry_s=retry_s, account=account, me=me)   # 动画故事
        from heroes import Heroes
        self.heroes = Heroes(self.planner, lambda *a: self.anime._image(*a), self._publish_image, log=log)   # 照片里没有的主角：定妆图

    def _publish_image(self, f):
        """分镜图传一份给手机看。传不上去（例如云端存储出问题）不能让已经画好、付过钱的图算失败：图留在 Mac 上，返回 ''。"""
        try:
            u = self.blob.put(f'myvideo/out/{Path(f).name}', Path(f).read_bytes(), 'image/jpeg', ttl_days=7)
            self.blob_err = ''
            return u
        except Exception as e:
            self.blob_err = blob_problem(e); self.log('分镜图传不上去', Path(f).name, self.blob_err)
            return ''

    def make_music(self, prompt, seconds):
        if prompt.startswith('file:'):   # 动态样片里已经做好的那首
            f = Path(prompt[5:]); return f.read_bytes(), f.suffix[1:]
        if prompt.startswith('asset:'):   # 用素材库里的音乐，不花钱
            return self._lib().audio(prompt[6:])
        if self.check_compass and (why := self.compass_reach()):
            raise PlanError(why)
        return self.planner.music(prompt, seconds)

    def _lib(self):
        if not self.library:
            raise ValueError('素材库没有启动')
        return self.library

    def skills_of(self, p):
        return [self._lib().skill(x['id']) for x in p.get('skill_assets') or []]

    # ---------- 数据库 ----------
    def _write(self, sql, args):
        """写库失败（断网、Turso 抖动）就重试，最长约 1 小时：任务 ID 和状态丢了会造成重复扣费或卡死。"""
        for i in range(60):
            try:
                return self.db.q(sql, args)
            except PermissionError:
                raise
            except Exception as e:
                if i == 59:
                    raise
                if i in (0, 10):
                    self.log('写库失败，重试中', type(e).__name__)
                time.sleep(min(60, self.retry_s * (i + 1)))

    def save(self, job):
        job['updated'] = time.time()
        st = job['status']
        self._put(job, 'status=?, tasks=?, updated=?, error=?',
                  [st, json.dumps(job['tasks'], ensure_ascii=False), job['updated'], job.get('error')])

    def _put(self, job, sets, args):
        """写进度。取到任务之后用户点过停止（stops 变了）就写不进去，抛 Stopped。"""
        if job.get('stops') is None:
            return self._write(f'UPDATE MyVideoJob SET {sets} WHERE id=?', args + [job['id']])
        _, n = self._write(f'UPDATE MyVideoJob SET {sets} WHERE id=? AND COALESCE(stops,0)=?', args + [job['id'], job['stops']])
        if n == 0:
            raise Stopped(job['id'])

    def alive(self, job):
        """等视频的时候每一轮看一眼有没有被停止。查不到（断网）就当没停。"""
        if job.get('stops') is None:
            return
        try:
            rows, _ = self.db.q('SELECT stops FROM MyVideoJob WHERE id=?', [job['id']])
        except Exception:
            return
        if rows and int(rows[0].get('stops') or 0) != job['stops']:
            raise Stopped(job['id'])

    def _stopped(self, job, jid):
        self.log('用户点了停止，不再继续', jid); self.wait_compass.pop(jid, None)
        if job:
            ids = _stop.muse_ids(job.get('tasks') or [])
            if ids and self.muse.db:
                _stop.cancel_muse(self.muse.db, ids)

    def save_all(self, job):
        """分镜阶段：参数（含分镜）也要写回。"""
        job['updated'] = time.time()
        self._put(job, 'status=?, params=?, tasks=?, updated=?, error=?',
                  [job['status'], json.dumps(job['params'], ensure_ascii=False), json.dumps(job['tasks'], ensure_ascii=False),
                   job['updated'], job.get('error')])

    def health(self, every=300):
        """手机页面要说清楚是哪里的问题：ai=个人 Claude 账号不能用的原因。每 5 分钟看一次，不花钱。
        能不能连 Compass 不在这里定时查（Shuning 12-22 定：不猜 VPN，真要用 Compass 的那一步开始前再查，见 compass_reach）。"""
        if not self.watch_health:
            return {}
        if time.time() - self.health_at > every:
            self.health_at = time.time()
            if self.planner.blocked or not self.pinged:
                self.planner.ping(); self.pinged = True
        return dict(ai=self.planner.blocked, **({'blob': self.blob_err} if self.blob_err else {}))

    def compass_reach(self):
        """开始一步要用 Compass 的活之前查一次能不能连上（只读、不花钱）。连得上返回 ''，否则返回给人看的原因。"""
        if not self.base:
            return 'Compass 没有配置'
        try:
            r = requests.get(self.base + '/models', headers={'Authorization': 'Bearer ' + self.token}, timeout=15)
        except requests.RequestException as e:
            return f'连不上 Compass（{type(e).__name__}）'
        if r.status_code == 403:
            return '连不上 Compass：公司 AI 网关拒绝了这台 Mac 现在的网络（返回 403），要换到能用 Compass 的网络'
        return ''

    def needs_compass(self, job, kind):
        """这一步要不要用 Compass：画分镜图要（Mac 主人的 Gemini 账号还有额度时不用）；生成/重做时，还要提交付费视频工具、或动画（配音、接尾帧）才要。
        Muse 我的账号不走 Compass。AI 配乐在视频拍完后才用，不为它拦住拍视频（2026-12-23：Muse 的视频因为配乐一直没开始）；
        到时候还连不上就先给没配乐的版本，页面上可以点「补上配乐」。"""
        if kind == 'draw':
            return bool(self.anime.account_out(job.get('owner')))
        if kind not in ('gen', 'redo'):
            return False
        p = job.get('params') or {}
        ts = job.get('tasks') or []
        if kind == 'redo' and any((t.get('partial') or {}).get('state') == 'queued' for t in ts):   # 只是把拍好的几段拼起来
            return False
        paid = lambda x: bool(x) and not TOOLS.get(x, {}).get('account')
        if p.get('mode') == 'anime':
            return True
        if kind == 'redo':
            return any(t.get('music_add') or any(h['status'] in ('queued', 'running') for h in t.get('hd') or [])
                       or any(paid(tk.get('tool') or t.get('tool')) for s in t.get('segs') or [] for tk in s.get('takes') or [] if tk['status'] in ('queued', 'submitting', 'running')) for t in ts)
        return any(paid(t.get('tool')) for t in ts if t.get('status') not in TASK_FINAL and (not t.get('segs') or any(s['status'] != 'done' for s in t['segs'])))

    def heartbeat(self, force=False):
        if force or time.time() - self.last_beat > 30:
            self.db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?) '
                      'ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat, info=excluded.info',
                      ['mac', time.time(), json.dumps({'active': len(self.active), **self.health()}, ensure_ascii=False)])
            self.last_beat = time.time()

    def load(self, jid):
        rows, _ = self.db.q('SELECT id, created, updated, status, prompt, params, tasks, request_url, error, stops, owner FROM MyVideoJob WHERE id=?', [jid])
        r = rows[0]
        return {'id': r['id'], 'status': r['status'], 'prompt': r['prompt'], 'params': json.loads(r['params']),
                'tasks': json.loads(r['tasks']), 'request_url': r.get('request_url'), 'error': r.get('error'), 'stops': int(r.get('stops') or 0), 'owner': r.get('owner')}

    # ---------- 主循环 ----------
    def resume(self):
        """接着处理重启前没做完的任务：写分镜到一半的重写（只花几分钱）；生成中的交给 pipeline（段落级防重提）。"""
        rows, _ = self.db.q("SELECT id, status FROM MyVideoJob WHERE status IN ('claimed','running','planning','drawing','redoing')", [])
        for r in rows:
            self.start(r['id'], {'planning': 'plan', 'drawing': 'draw', 'redoing': 'redo'}.get(r['status'], 'gen'))

    def tick(self):
        self.heartbeat()
        for st, new, kind in (('plan_queued', 'planning', 'plan'), ('draw_queued', 'drawing', 'draw'), ('queued', 'claimed', 'gen'), ('redo_queued', 'redoing', 'redo')):
            rows, _ = self.db.q(f"SELECT id, error FROM MyVideoJob WHERE status='{st}' ORDER BY created LIMIT 20", [])
            took = 0
            for r in rows:
                if took >= 3:
                    break
                if r['id'] in self.active:   # 停止后马上又提交：等上一条线程退出再取，不然没人做
                    continue
                if (r.get('error') or '').startswith('连不上 Compass') and time.time() - self.wait_compass.get(r['id'], 0) < 120:
                    continue
                took += 1
                _, n = self.db.q(f"UPDATE MyVideoJob SET status='{new}', updated=? WHERE id=? AND status='{st}'", [time.time(), r['id']])
                if n == 1:
                    self.log({'plan': '取到分镜任务', 'draw': '取到画图任务', 'gen': '取到生成任务', 'redo': '取到重做任务'}[kind], r['id'])
                    self.start(r['id'], kind)   # 读任务、取照片都在线程里做，出错会重试并写回结局

    def cache_dir(self, job):
        return self.out / '.req' / job['id']

    def draft_photo(self, ref):
        jid, index = ref['draft'], ref.get('index')
        if not isinstance(jid, str) or not re.fullmatch(r'[0-9]{8}-[0-9]{6}-[a-f0-9]{6}', jid) or type(index) is not int or not 0 <= index < 9:
            raise ValueError('分镜照片引用不正确')
        f = self.out / '.req' / jid / f'img{index + 1:02d}.jpg'
        try:
            return f.read_bytes()
        except FileNotFoundError:
            raise ValueError('原分镜照片已过期，请重新添加照片') from None

    def previews(self, job):
        from maclib import to_jpeg
        try:
            return ['data:image/jpeg;base64,' + base64.b64encode(to_jpeg(
                self.cache_dir(job) / f'img{i+1:02d}.jpg', 240, 7)).decode()
                for i in range(int(job['params'].get('n_images', 0)))]
        except (OSError, ValueError, subprocess.SubprocessError):
            return []

    def fetch_images(self, job):
        """照片从云端取下来就删掉云端那份，存在 Mac 本地缓存里，直到生成结束（分镜确认可能要等一会儿）。
        返回照片列表；该有照片却取不到时返回 None。"""
        d = self.cache_dir(job)
        url = job.get('request_url')
        if url:
            data = json.loads(self.get(url))
            got = [self.draft_photo(u) if isinstance(u, dict) and 'draft' in u else
                   self._lib().photo(u['asset'], u.get('frame', 'first')) if isinstance(u, dict) else base64.b64decode(u.split(',', 1)[1])
                   for u in data.get('images', [])]   # 素材库引用在这里换成真正的照片；取不到就报错，不会少一张照片继续做
            d.mkdir(parents=True, exist_ok=True)
            for i, b in enumerate(got):
                (d / f'img{i + 1:02d}.jpg').write_bytes(b)
            try:
                self.blob.delete([url])   # 家庭照片不在云端多留
            except Exception:
                pass
            self.db.q('UPDATE MyVideoJob SET request_url=NULL WHERE id=?', [job['id']])
            job['request_url'] = None
        imgs = [f.read_bytes() for f in sorted(d.glob('img*.jpg'))] if d.exists() else []
        want = int(job['params'].get('n_images') or 0)
        return imgs if len(imgs) >= want else None

    def cleanup_cache(self, days=3):
        root = self.out / '.req'
        if root.exists():
            for d in root.iterdir():
                if not d.is_dir() or time.time() - d.stat().st_mtime <= days * 86400:
                    continue
                # 两个队列共用一个目录，只清理自己队列里的任务。
                rows, _ = self.db.q('SELECT status, params FROM MyVideoJob WHERE id=?', [d.name])
                if not rows or rows[0]['status'] not in ('planned', 'plan_failed', 'done', 'needs_fix', 'failed'):
                    continue
                row = rows[0]
                params = json.loads(row['params'])
                params.pop('photo_previews', None)
                if row['status'] in ('planned', 'plan_failed'):
                    params['photos_expired'] = True
                _, n = self.db.q('UPDATE MyVideoJob SET params=? WHERE id=? AND status=? AND params=?',
                                 [json.dumps(params, ensure_ascii=False), d.name, row['status'], row['params']])
                if n:
                    shutil.rmtree(d, ignore_errors=True)
        for f in self.out.glob('*_*'):   # 分段和配乐留 30 天，供单段重做；成片不动
            if re.search(r'_((hd\d+_)?seg\d+(_take\d+)?\.mp4|music\.(?!mp4$)\w+|photo\d+\.jpg)$', f.name) and time.time() - f.stat().st_mtime > SEG_KEEP_DAYS * 86400:
                f.unlink(missing_ok=True)
        def status(jid):
            rows, _ = self.db.q('SELECT status FROM MyVideoJob WHERE id=?', [jid])
            return rows[0]['status'] if rows else None
        self.anime.cleanup(status)

    def start(self, jid, kind='gen'):
        with self.lock:
            if jid in self.active:
                return
            self.active.add(jid)
        threading.Thread(target=self.run_job, args=(jid, kind), daemon=True).start()

    def run_job(self, jid, kind='gen'):
        """意外出错重试 3 次；仍不行就写明失败，绝不让手机一直转圈。"""
        job = None; blocked = False
        try:
            for i in range(3):
                try:
                    job = job or self.load(jid)
                    if job['status'] not in ('claimed', 'running', 'planning', 'drawing', 'redoing'):   # 刚取到、还没读就被停止了
                        return
                    # 已经有生成任务（“跳过分镜”写完分镜后）就只接着生成，不再重写分镜、重建任务
                    fresh = kind != 'gen' or job['status'] == 'claimed'   # 重启后接着做的（running）可能已经提交过，不在这里拦
                    if i == 0 and fresh and self.check_compass and self.needs_compass(job, kind) and (why := self.compass_reach()):
                        self.log('连不上 Compass，这一步先不做', jid, kind)
                        if kind == 'gen':   # 还没提交任何东西：回到排队，网络恢复后自动接着做；页面上写明在等什么
                            self.wait_compass[jid] = time.time()
                            self._put(job, "status='queued', error=?, updated=?", [why + '（还没提交，没有扣费；连上后自动开始）', time.time()])
                            return
                        err = why + '（这一步没提交，没有扣费；换好后再点一次）'; blocked = True
                        break
                    if (job.get('error') or '').startswith('连不上 Compass'):   # 之前因为连不上退回排队，现在连上了：去掉那句提示
                        job['error'] = None; self.wait_compass.pop(jid, None)
                    if kind == 'redo':
                        self.redo(job)
                    elif kind == 'draw' and job['params'].get('mode') != 'anime':
                        self.draw_hero(job)
                    elif kind == 'draw':
                        self._lib(); self.anime.draw(job, self.save_all)
                    elif kind == 'plan' and not job['tasks']:
                        self.make_plan(job)
                    else:
                        self.process(job)
                    return
                except Exception as e:
                    self.log(traceback.format_exc())
                    err = f'Mac 处理出错：{type(e).__name__}: {e}'[:300]
                    if i < 2:
                        time.sleep(self.retry_s * (i + 1))
            if kind == 'draw' and job and job['params'].get('mode') != 'anime':   # 定妆图没画成：回到分镜这一步，可以再点
                h = (job['params'].get('storyboard') or {}).get('hero') or {}; h.update(want=None, error=err)
                job.update(status='planned', error=None); self.save_all(job); return
            if kind == 'draw':   # 画好的图都还在，回到看图这一步，可以重画
                if job is None:
                    self._write("UPDATE MyVideoJob SET status='drawn', error=?, updated=? WHERE id=?", [err, time.time(), jid]); return
                for f in list(job['params'].get('frames') or []) + list((job['params'].get('plates') or {}).values()):
                    if f['status'] in ('todo', 'drawing'):
                        f.update(status='done' if f['v'] else 'failed', error=err)
                drawn = [f for f in list(job['params'].get('frames') or []) + list((job['params'].get('plates') or {}).values()) if f.get('v')]
                # 连不上 Compass、一张都没画：回到分镜这一步，连上后直接再点「画分镜图」
                job.update(status='drawn' if drawn or not blocked else 'planned', error=err); self.save_all(job); return
            if kind == 'redo':   # 重做出错：原来的成片不能因此变成失败
                if job is None:
                    self._write("UPDATE MyVideoJob SET status=CASE WHEN tasks LIKE '%\"qc\": \"needs_fix\"%' THEN 'needs_fix' ELSE 'done' END, error=?, updated=? WHERE id=?", [err, time.time(), jid]); return
                for t in job['tasks']:
                    for s in t.get('segs') or []:
                        for tk in s.get('takes') or []:
                            if tk['status'] in ('queued', 'submitting', 'running'):
                                tk.update(status='failed' if tk['status'] == 'queued' else 'unknown',
                                          error=('没有提交、没有扣费：' if tk['status'] == 'queued' else '请到 Compass 核对：') + err)
                    for h in t.get('hd') or []:
                        if h['status'] in ('queued', 'running'):
                            sent = any(p.get('task_id') or p['status'] == 'submitting' for p in h['parts'])
                            h.update(status='unknown' if sent else 'failed', error=('请到 Compass 核对：' if sent else '没有提交、没有扣费：') + err)
                    if (t.get('fix') or {}).get('status') in ('queued', 'writing'):
                        t['fix'].update(status='failed', error=err)
                    t['restitch'] = False
                    if t.pop('music_add', None):
                        t['redo_error'] = '配乐没补上：' + err
                    if (t.get('partial') or {}).get('state') == 'queued':
                        t['partial'].update(state='failed', error=err)
                job.update(status=_qc.job_status(job['tasks']), error=None); self.save_all(job); return
            if job is None:
                st = 'plan_failed' if kind == 'plan' else 'failed'
                self._write('UPDATE MyVideoJob SET status=?, error=?, updated=? WHERE id=?', [st, err, time.time(), jid]); return
            for t in job['tasks']:
                if t['status'] not in TASK_FINAL:
                    t.update(status='unknown', error=err)
            job.update(status='failed' if job['tasks'] else 'plan_failed', error=err)
            self.save_all(job)
        except Stopped:
            self._stopped(job, jid)
        except Exception:
            self.log('任务状态没能写回', jid, traceback.format_exc())
        finally:
            with self.lock:
                self.active.discard(jid)

    # ---------- 分镜 ----------
    def rewrite_plan(self, job):
        """想法改了只重写分镜文字；失败就保留原来的分镜，可以继续用。"""
        p = job['params']; err = None
        try:
            p['storyboard'] = self.planner.rewrite(job['prompt'], p['storyboard'], p['duration'], p.get('tools'), self.skills_of(p))
        except (PlanError, ValueError, LookupError) as e:
            err = f'分镜没重写成功，下面还是原来的：{str(e)[:160]}'
        p.pop('rewrite', None)
        p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()
        job.update(status='planned', error=err); self.save_all(job)
        self.log('分镜按新想法重写' + ('失败' if err else '好了'), job['id'])

    def draw_hero(self, job):
        """画定妆图、或把主角画进照片（见 heroes.py）；画完回到分镜这一步。"""
        p = job['params']; images = self.fetch_images(job)
        if images is None:
            p['storyboard']['hero'].update(want=None, error='照片已经不在了，请重新提交'); job.update(status='planned'); self.save_all(job); return
        def save():
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage(); self.save_all(job)
        self.heroes.draw(job, images, self.cache_dir(job), save)
        self.log('主角图', job['id'], p['storyboard']['hero'].get('error') or '画好了')

    def make_plan(self, job):
        p = job['params']
        if p.get('mode') == 'anime':
            try:
                p['storyboard'] = self.anime.write(job); job.update(status='planned', error=None)
            except PlanError as e:
                job.update(status='plan_failed', error=str(e)[:300])
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage(); self.save_all(job)
            self.log('动画分镜', job['id'], job['status']); return
        if p.get('rewrite') and p.get('storyboard'):
            return self.rewrite_plan(job)
        try:
            images = self.fetch_images(job); extra = self.skills_of(p)
        except (ValueError, LookupError) as e:
            job.update(status='plan_failed', error=str(e)[:200]); self.save_all(job); return
        if images is None:
            job.update(status='plan_failed', error='照片已经不在了，请重新提交'); self.save_all(job); return
        if images and not p.get('auto'):
            p['photo_previews'] = self.previews(job)
        try:
            sb = self.planner.storyboard(job['prompt'], images, p['duration'], p.get('tools'), extra, p.get('resolution') or '480p')
        except PlanError as e:
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()
            job.update(status='plan_failed', error=str(e)); self.save_all(job)
            # 留到缓存到期，允许从失败的分镜重新看图。
            self.log('分镜失败', job['id'], str(e)); return
        p['storyboard'] = sb; asked = None
        if p.get('auto') and _hero.active(sb):   # 选了「跳过分镜」，但照片里没有主角：先停下来定样子，不拿额度去碰运气
            p['auto'] = False; p['photo_previews'] = self.previews(job)
            asked = f'照片里没有「{_hero.names(sb)}」，直接生成的话每一段都会长得不一样。先在下面定好它的样子，再生成视频。'
        p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()
        if not p.get('auto'):
            job.update(status='planned', error=asked); self.save_all(job)
            self.log('分镜写好了，等手机确认', job['id'], sb['tool']); return
        # 跳过分镜：按推荐直接生成（提交时已按推荐范围的最高价做过预算检查）
        try:
            newp, tasks, total = confirm_plan(p)
            if total > self.max_usd:
                raise ValueError(f'预估 ${total} 超过单次上限 ${self.max_usd}')
        except ValueError as e:
            job.update(status='plan_failed', error=str(e)); self.save_all(job); return
        job.update(params=newp, tasks=tasks, status='running', error=None); self.save_all(job)
        self.log('跳过分镜，直接生成', job['id'], [t['name'] for t in tasks])
        self.process(job)

    # ---------- 生成 ----------
    def process(self, job):
        p = job['params']
        d = self.cache_dir(job)
        if p.get('mode') == 'anime' and not any(x.get('task_id') for t in job['tasks'] for x in t['segs']):   # 选好的分镜图就是每一镜的首帧；提交后用缓存里那份，不再变
            d.mkdir(parents=True, exist_ok=True)
            for i, b in enumerate(self.anime.images(job)):
                (d / f'img{i + 1:02d}.jpg').write_bytes(b)
        images = heroes.overlay(p.get('storyboard'), self.fetch_images(job))   # 首次从云端取，之后（确认分镜、重启）用 Mac 本地缓存；照片里没有的主角已经画进去
        job['status'] = 'running'
        self.direct(job, images)
        if p.get('mode') == 'anime' and p.get('voice', True) is not False:   # 有台词却没配音（2026-12-22：拼片时跳过了写提示词那一步，配音也跟着没做，片子只有字幕没声音）
            for t in job['tasks']:
                if t['status'] not in TASK_FINAL and not any(q.get('voice') for q in t.get('cues') or []) and any(s.get('line') for s in (p.get('storyboard') or {}).get('shots') or []):
                    try:
                        t['cues'], errs = self.anime.voices(job, [x['duration'] for x in t['segs']], True)
                        if errs:
                            t['warn'] = '；'.join(x for x in [t.get('warn'), *errs[:4]] if x)
                    except Exception as e:
                        t['warn'] = '；'.join(x for x in [t.get('warn'), f'配音没做成：{str(e)[:120]}'] if x); self.log('补配音没做成', job['id'], str(e)[:160])
        music = None
        if p.get('sound') == 'music':
            from _core import DEFAULT_MUSIC
            music = 'asset:' + p['music_asset']['id'] if p.get('music_asset') else p.get('music') or DEFAULT_MUSIC
            had = next((f for f in self.out.glob(f'{job["id"]}_music.*') if f.suffix != '.mp4'), None) if p.get('mode') == 'anime' else None
            if had:
                music = f'file:{had}'
        self.scout_ctx[job['id']] = (job, images)
        try:
            self.pipe.run(job['id'], job['tasks'], job['prompt'], p['ratio'], images, save=lambda: self.save(job),
                          audio=p.get('audio', True), n_img=p.get('n_images'), music=music,
                          photos=_hero.photos_of(p.get('storyboard')), alive=lambda: self.alive(job))
        finally:
            self.scout_ctx.pop(job['id'], None)
        if any(t['status'] == 'held' for t in job['tasks']):   # 试拍那段有严重问题：停下来等用户决定，照片缓存留着，回答后接着拍
            job['status'] = 'held'
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage(); self.save_all(job)
            self.log('等用户决定要不要继续', job['id']); return
        p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()   # 配乐
        for i, b in enumerate(images or []):   # 原照片在 Mac 上留 30 天（不上传）：重做第一段开头、最后一段结尾时用原图，不用视频截图（Seedance 会把截图当真人拒收）
            (self.out / f'{job["id"]}_photo{i + 1}.jpg').write_bytes(b)   # 自动重做也要用，所以在复核之前存好
        self.settle(job, images)
        shutil.rmtree(d, ignore_errors=True)
        self.log('任务结束', job['id'], [(t['name'], t['status'], t.get('actual_duration')) for t in job['tasks']])

    def redo(self, job):
        """单段重做 / 换版本（见 segredo.py）。原成片在新成片拼好之前一直可用。
        结束后按复核结论定整单状态。停止后交来的、只拍好一部分的视频也在这里拼（t['partial']）。"""
        job['status'] = 'redoing'
        for t in job['tasks']:
            if (t.get('partial') or {}).get('state') == 'queued':
                self.pipe.partial(job['id'], t); self.save(job)
        self._run_redo(job)
        job['params']['ai_usage'] = job['params'].get('ai_usage', []) + self.planner.take_usage()
        job['error'] = None
        self.settle(job, None)
        self.log('重做结束', job['id'], job['status'])

    def _run_redo(self, job):
        import hires
        from segredo import Redo, share_with
        r = Redo(base=self.base, token=self.token, submit=self.submit, check=self.check, get=self.get, planner=self.planner,
                 publish=self.pipe.publish, outdir=self.out, log=self.log, check_s=self.check_s, sleep=lambda s: (time.sleep(s), self.alive(job)),
                 share=self.share or share_with(self.blob),
                 skills_of=lambda: self.skills_of(job['params']),
                 unshare=self.unshare or (lambda u: self.blob.delete([u])), learn=self._learn, hints=self.hints)
        if job['params'].get('mode') == 'anime':
            pic = lambda k: (lambda f: f.read_bytes() if f.is_file() else None)(self.out / f'{job["id"]}_photo{k + 1}.jpg')
            for t in job['tasks']:
                want = {k for k, s in enumerate(t.get('segs') or []) if any(x['status'] == 'queued' for x in s.get('takes') or [])} | ({x['seg'] for x in t['fix']['items']} if (t.get('fix') or {}).get('status') == 'queued' else set())
                if want and t.get('status') == 'done':
                    self.anime.vet_ends(job, t, pic, want); self.save(job)
        r.run(job, save=lambda: self.save(job))
        hires.run(r, job, save=lambda: self.save(job))

    def settle(self, job, images):
        """成片复核 → 定结局：有严重问题的成片不算完成（needs_fix），先给用户看第一版，由用户选哪段要重做。
        Muse 我的账号也一样不自动重做（Shuning 2027-01-02 定）：不花 Compass 的钱，但会用掉他每周的额度——
        以前自动把 4 段全重做了一遍，额度用完、多等了 20 分钟，问题还在。"""
        self.review(job, images)
        job['status'] = _qc.job_status(job['tasks'])
        job['params']['ai_usage'] = job['params'].get('ai_usage', []) + self.planner.take_usage()
        self.save_all(job)

    def review(self, job, images):
        """成片先给用户看，再让 AI 挑毛病；复核失败不影响成片。"""
        p = job['params']
        for t in job['tasks']:
            if t['status'] != 'done' or t.get('review') or not t.get('local') or not Path(t['local']).exists():
                continue
            t['reviewing'] = True; self.save(job)
            try:
                t['review'] = self.planner.review(t['local'], job['prompt'], p.get('storyboard'), t['segs'], images, t.get('cut_times'), title=t.get('title') or '')
                if p.get('mode') != 'anime':
                    self._learn(lambda db: _lessons.note_review(db, t['tool'], t['review'], job=job['id']))
            except Exception as e:
                t['review'] = dict(error=str(e)[:200]); self.log('成片复核没做成', job['id'], str(e)[:160])
            t.pop('reviewing', None)
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()
            self.save_all(job)

    @staticmethod
    def _own_pics(s, images):
        """这一段自己的首尾图（动画：这一镜的分镜图），不把别的镜的图拿来比。"""
        return [images[k] for k in (s.get('first'), s.get('last')) if isinstance(k, int) and not isinstance(k, bool) and images and 0 <= k < len(images)]

    def chain_frame(self, t, s, video, images):
        job = next(j for j, _ in list(self.scout_ctx.values()) if any(x is t for x in j['tasks']))
        self.anime.chain(job, t, s, video, images)

    def scout_check(self, job_id, t, s):
        """难的一段先拍完：AI 只看这一段，返回严重问题（中文一句一条）；接缝、照片类不算（单段看不出）。"""
        job, images = self.scout_ctx.get(job_id) or (None, None)
        if not job:
            return []
        p = job['params']; anime = p.get('mode') == 'anime'
        r = self.planner.review(s['local'], job['prompt'], p.get('storyboard'), [dict(s, i=0)], self._own_pics(s, images) if anime else images)
        if not anime:   # 动画不写经验库（经验库只给照片视频用）
            self._learn(lambda db: _lessons.note_scout(db, t['tool'], r, job=job_id, seg=next((k for k, x in enumerate(t['segs']) if x is s), None), mode=p.get('mode')))
        return [f'{x.get("type") or "问题"}：{x.get("desc")}' for x in r.get('issues') or []
                if x.get('severity') == 'high' and x.get('type') not in ('接缝', '照片', '剧情')]

    def scout_fix(self, job_id, t, s, issues):
        """免费工具试拍那段有严重问题：用「按问题改提示词」（planner.revise，和单段重做同一个）给这一段打补丁，返回是否改了。
        改法判断「改文字没用」（一处都没改）就不重拍，免得白等。"""
        job, images = self.scout_ctx.get(job_id) or (None, None)
        old = s.get('prompt_en') or ''
        if not job or len(old) < 80:
            return False
        pics = self._own_pics(s, images)
        seg = dict(key='redo', i=s['i'], first=0, last=1 if len(pics) > 1 else None, duration=s['duration'], beat=s.get('beat') or '', has_prev=False, has_next=False)
        r = self.planner.revise(job['prompt'], seg, t['tool'], old, [dict(who='ai', at=None, desc=x) for x in issues], pics, s.get('local'), pics,
                                {}, self.skills_of(job['params']))
        if not r.get('prompt') or r['prompt'] == old:
            return False
        s.update(prompt_en=r['prompt'], scout_prompt1=old, scout_triage=r.get('triage'))
        return True

    def _learn(self, fn):
        """经验库记账：出错只记日志，不影响视频。"""
        if self.lessons is None:
            return
        try:
            fn(self.lessons)
        except Exception as e:
            self.log('经验库没记上', type(e).__name__, str(e)[:120])

    def hints(self, tool, mode=None):
        try:
            return _lessons.hints(self.lessons, tool, mode) if self.lessons is not None else ''
        except Exception:
            return ''

    def direct(self, job, images):
        """用 skills/ 里的导演 skill 把分镜写成英文提示词，存进每段的 prompt_en（已写过的不重写）。
        同一工具的几条共用一份；写不出来就停在这里、不提交视频（视频几美元一条，不拿简单提示词硬做）。"""
        from _core import attach_beats, seg_keys
        p = job['params']; sb = p.get('storyboard')
        if not sb:
            return
        if p.get('mode') == 'anime':
            for t in job['tasks']:
                if t['status'] in TASK_FINAL or any(x.get('task_id') for x in t['segs']) or all(x.get('prompt_en') for x in t['segs']):
                    continue
                try:
                    t['cues'], errs = self.anime.voices(job, [x['duration'] for x in t['segs']], p.get('voice', False))   # 先有声音，动作按说话的时间来设计
                    if errs:
                        t['warn'] = '；'.join(errs[:4])
                    self.anime.vet_ends(job, t, lambda k: images[k] if images and k < len(images) else None)   # 先核首尾图，再按最后用的图写提示词
                    self.anime.direct(job, t, images or [])
                except Exception as e:
                    t.update(status='failed', error=f'动作提示词没写成，视频还没开始生成、没有扣视频费：{str(e)[:160]}'); self.log('动画提示词失败', job['id'], str(e)[:160])
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage(); self.save_all(job)
            return
        miss = p.get('beats_missing')
        if miss and not any(x.get('task_id') for t in job['tasks'] for x in t['segs']):   # 看图后改了时长 / 工具，多出来的段先补写
            try:
                sb['beats'].update(self.planner.fill_beats(job['prompt'], sb, miss, self.skills_of(p)))
            except Exception as e:
                for t in job['tasks']:
                    if t['status'] not in TASK_FINAL:
                        t.update(status='failed', error=f'新增的段落没写成分镜，视频还没开始生成、没有扣视频费：{str(e)[:160]}')
                self.log('补写分镜失败', job['id'], str(e)[:160])
            else:
                for t in job['tasks']:
                    attach_beats(t['segs'], sb['beats'])
                p['beats_missing'] = []
            p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()
            self.save_all(job)
        todo = {}
        for t in job['tasks']:
            if t['status'] in TASK_FINAL or any(x.get('task_id') for x in t['segs']):
                continue   # 已经开始提交的不动，保证重启后提示词不变
            for x, k in zip(t['segs'], seg_keys(t['segs'])):
                x['key'] = k
            if not all(x.get('prompt_en') for x in t['segs']):
                todo.setdefault(t['tool'], []).append(t)
        for tool, ts in todo.items():
            try:
                from pipeline import framed, target_ratio   # 给导演看的就是真正发出去的那张（裁好的），不然它不知道谁不在画面里
                sb = dict(sb, photos=_hero.photos_of(sb)); ph = sb.get('photos') or []; v = target_ratio(ts[0], p.get('ratio', 'adaptive'))
                seen = [framed(b, v, ph[i] if i < len(ph) else None) for i, b in enumerate(images or [])]
                prompts, problems = self.planner.compile(job['prompt'], sb, tool, ts[0]['segs'], seen, p.get('sound', 'music'), self.skills_of(p), lessons=self.hints(tool))
            except Exception as e:
                for t in ts:
                    t.update(status='failed', error=f'导演提示词没写成，视频还没开始生成、没有扣视频费：{str(e)[:160]}')
                self.log('导演提示词失败', job['id'], tool, str(e)[:160]); continue
            for t in ts:
                for x in t['segs']:
                    x['prompt_en'] = prompts[x['key']]
                    if problems.get(x['key']):
                        x['prompt_lint'] = problems[x['key']]
                t['skills_used'] = self.planner.skills_for(job['prompt'], sb.get('photos'), len(images or []), self.skills_of(p), len(t['segs']) > 1, tool=tool)
                t['skills'] = [d['name'] for d in t['skills_used']]
            self.log('导演提示词写好', job['id'], tool, f'{len(prompts)} 段', f'{len(problems)} 段仍有小问题' if problems else '全部过检')
        p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage()
        if todo:
            self.save_all(job)

    def loop(self, stop=None):
        self.watch_health = True; self.check_compass = True
        while not (stop and stop.is_set()):   # 开机时可能还没网：一直试到连上，不能让线程退出
            try:
                _stop.ensure(self.db); self.heartbeat(force=True); self.cleanup_cache(); self.resume()
                break
            except Exception as e:
                self.log('启动时连不上队列，稍后重试', type(e).__name__)
                time.sleep(max(self.poll_s, .05))
        while not (stop and stop.is_set()):
            try:
                self.tick()
            except Exception as e:
                self.log('队列检查出错', type(e).__name__, str(e)[:200])
            time.sleep(self.poll_s)


def blob_problem(e):
    """把云端存储（Cloudflare R2）的报错翻成人话。"""
    code = getattr(getattr(e, 'response', None), 'status_code', None)
    if code in (401, 403):
        return '手机用的存储（Cloudflare R2）拒绝上传（密钥失效或没权限）'
    if code == 507 or 'quota' in str(e).lower():
        return '手机用的存储（Cloudflare R2）满了'
    return f'手机用的存储（Cloudflare R2）上传失败：{type(e).__name__}'


def from_env(env, base, token, outdir, log=print, claude_key='', library=None, claude_accounts=(), codex='', muse=None, account=None, me=''):
    """server.py 用：配置齐全才返回 Worker。"""
    from _mvqueue import turso_from_env, store_from_env
    db = turso_from_env(env)
    store = store_from_env(env)
    if not (db and store and base and token):
        return None
    return Worker(db, store, base, token, outdir, log=log, claude_key=claude_key, library=library, claude_accounts=claude_accounts, codex=codex, muse=muse, account=account, me=me)


if __name__ == '__main__':
    import server   # 复用 server.py 读配置的逻辑
    w = from_env(server.RELAY_ENV, server.BASE, server.TOKEN, server.OUTS, claude_key=server.CLAUDE_KEY)
    if not w:
        sys.exit('缺少 TURSO_* / R2_* / Compass 配置')
    print('取件员已启动，每 5 秒检查一次队列')
    w.loop()

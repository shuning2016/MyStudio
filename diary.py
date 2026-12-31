"""日记变漫画：family.fuofuo.com 里保存的日记，自动画成四格漫画，可选再用 Shuning 的 Muse 账号做一段视频。

交接单是 Turso 里的 DiaryArt 表（网站建、网站排队，这里取），约定写在 Fuofuo 仓库的 docs/diary-comic.md。
一篇的流程（中间不用人管）：
  queued → drawing：写分镜（四格：谁、穿什么、在哪、画什么、旁白、台词）→ 四格同时画 → 看一遍有没有画错（错的重画一次）并给气泡选位置
         → 排版成 p1–p4.jpg 和 page.jpg → 直传网站自己的存储 → done，从这时起在相框显示一周
  videoStatus queued → making：第一格当首帧交给 Muse → 做好后转成相框能放的格式 → 上传 → done
  saveStatus queued：把整页和视频放进这个人的素材库「成品」

花钱的只有画图（每格约 $0.07，一篇约 $0.3–0.5）。每一步的结果都留在 outputs/diary/<单号>-<第几版>/，重启、断网、重试都从断的地方接着做，不重复花钱。
日记是私事：全文只给 Shuning 个人的 Claude 订阅（不走公司席位），画图和 Muse 只看得到画面描述；日志里不写标题和正文。
"""
import base64, html, json, os, re, shutil, subprocess, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from maclib import to_jpeg
from pipeline import ffmpeg_bin
from planner import Planner, PlanError, parse_json

STYLE = 'C'                       # 手绘：和样张、素材库的角色设定一致
W, H = 1200, 900                  # 每一格
WEEK = 7 * 86400
VIDEO_S = 15
NETWORK_WAIT = 120                # 连不上 Compass / 网站：隔这么久再试
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
COLS = 'id, ownerId, author, day, title, body, rev, status, videoStatus, onFrame, images, videoKey, museId, saveStatus'


class Gone(Exception):
    """日记删了，或者点了重新画：手上这版不用再做。"""


class Later(Exception):
    """现在做不了（没连公司网络、网站没回应）：不算失败，过会儿自动再试。"""


class Diary:
    def __init__(self, db, library, anime, muse, site, key, out, owned, log=print, reach=lambda: '', post=requests.post, put=requests.put,
                 get=requests.get, planner=None):
        """owned(用户号)->这个人的素材库；reach()->连不上 Compass 的原因（空=能连）。"""
        self.db, self.library, self.anime, self.muse, self.owned, self.log, self.reach = db, library, anime, muse, owned, log, reach
        self.site, self.key, self.out = site.rstrip('/'), key, Path(out) / 'diary'
        self.post, self.put, self.get = post, put, get
        self.planner = planner
        self.wait = {}            # 单号 → 几点以后再试
        self.busy = set(); self.lock = threading.Lock()

    # ---------- 取活 ----------
    def resume(self):
        """重启前画到一半的重新排队：画好的格子都在本机，不会重画。"""
        self.db.q("UPDATE DiaryArt SET status='queued', updatedAt=? WHERE status='drawing'", [time.time()])

    def tick(self):
        now = time.time()
        rows, _ = self.db.q(f"SELECT {COLS} FROM DiaryArt WHERE status IN ('queued') OR (status='done' AND "
                            "(videoStatus IN ('queued','making') OR saveStatus='queued')) ORDER BY queuedAt LIMIT 10", [])
        self.forget()
        for r in rows:
            r['rev'] = int(r['rev'])
            step = 'draw' if r['status'] == 'queued' else 'save' if r['saveStatus'] == 'queued' else 'video'
            job = (r['id'], step)
            with self.lock:
                if job in self.busy or self.wait.get(job, 0) > now or (step == 'draw' and any(s == 'draw' for _, s in self.busy)):
                    continue      # 一次只画一篇
                self.busy.add(job)
            threading.Thread(target=self.run, args=(r, step), daemon=True).start()

    def forget(self):
        """日记的主人说了「不要」的漫画：这台 Mac 上的底稿也删掉。"""
        if not self.out.exists() or not any(self.out.iterdir()):
            return
        rows, _ = self.db.q("SELECT id FROM DiaryArt WHERE status='declined'", [])
        for r in rows:
            name = re.sub(r'[^A-Za-z0-9_-]', '', r['id'])
            if any(i == r['id'] for i, _ in self.busy) or not name:
                continue                              # 手上还在画的那版先停下（版本号变了会自己停），下一轮再删
            for d in self.out.glob(f'{name}-[0-9]*'):
                shutil.rmtree(d, ignore_errors=True); self.log('主人说不要，底稿删了', r['id'])

    def run(self, r, step):
        job = (r['id'], step); col = {'draw': ('status', 'error'), 'video': ('videoStatus', 'videoError'), 'save': ('saveStatus', 'saveError')}[step]
        try:
            getattr(self, step)(r)
            self.wait.pop(job, None)
            if step == 'video':
                self.wait[job] = time.time() + 30     # Muse 做一段要很久，半分钟看一次
        except Gone:
            self.log('这篇已经删了或重画，停下', r['id'])
        except Later as e:
            self.wait[job] = time.time() + NETWORK_WAIT
            self.log('先等等', r['id'], step, str(e)[:120])
            back = {'draw': 'queued', 'save': 'queued'}.get(step)
            self._try(r, **({col[0]: back} if back else {}), **{col[1]: str(e)[:200]})
        except Exception as e:
            why = str(e) if isinstance(e, (PlanError, ValueError, LookupError)) else f'{type(e).__name__}'
            self.log('没做成', r['id'], step, type(e).__name__, str(e)[:200])
            self._try(r, **{col[0]: 'failed', col[1]: why[:200]})
        finally:
            with self.lock:
                self.busy.discard(job)

    def loop(self, stop=None, poll_s=8):
        ready = False
        while not (stop and stop.is_set()):
            try:
                if not ready:
                    self.resume(); ready = True
                self.tick()
            except Exception as e:
                self.log('检查日记出错', type(e).__name__, str(e)[:160])
            time.sleep(poll_s)

    def _set(self, r, **kv):
        _, n = self.db.q(f"UPDATE DiaryArt SET {', '.join(f'{k}=?' for k in kv)}, updatedAt=? WHERE id=? AND rev=?", [*kv.values(), time.time(), r['id'], r['rev']])
        if not n:
            raise Gone()

    def _try(self, r, **kv):
        try:
            self._set(r, **kv)
        except Exception as e:
            self.log('状态没写回', r['id'], type(e).__name__)

    def dir(self, r):
        d = self.out / f'{re.sub(r"[^A-Za-z0-9_-]", "", r["id"])}-{r["rev"]}'; d.mkdir(parents=True, exist_ok=True)
        return d

    # ---------- 1 分镜 ----------
    def cast(self):
        from _anime import roster, scenes
        lib = self.owned(None)                        # 全家的角色和场景都在 Shuning 的素材库里
        return roster(lib, STYLE), [s for s in scenes(lib, style=STYLE) if '俯视' not in s['name']]

    def storyboard(self, r, ros, scn):
        f = self.dir(r) / 'storyboard.json'
        if f.exists():
            return json.loads(f.read_text())
        people = '\n'.join(f'- {k}：衣服可选 {("、".join(c["outfits"]) or "（没有，留空）")}' for k, c in ros['chars'].items())
        places = '\n'.join(f'- {s["id"]}：{s["name"]}。{s["note"][:90]}' for s in scn)
        ask = f'''把下面这篇家庭日记改成一页四格漫画的分镜。读者是写日记的人和家里人，看了要会心一笑，又认得出就是那一天。

写日记的人：{r["author"]}（正文里的「我」）。日期：{r["day"]}
标题：{r["title"]}
正文：
"""
{r["body"][:8000]}
"""

家里人（名字照抄。日记和署名里也会这样叫：Ke、Wang Ke=王珂，Jia、Wang Jia=王珈，Xihua=西花，Hanli、Mom=妈妈，Shuning、Dad=爸爸）：
{people}
{ros["notes"][:1500]}

现成的场景（对得上才用，scene 照抄编号；对不上就 scene 留空，在 place 用英文写清楚那是什么地方）：
{places}

要求：
- 正好 4 格，起承转合，挑日记里最有画面、最好玩的几刻。只演日记里写了的事，不添没发生过的情节，不加日记没说的结论。日记里难过、生气的事要温柔地画，不拿来取笑；责罚、受伤、争吵画成轻的，不画打、不画血。
- who：这一格里看得见的家里人和衣服。最多 4 个。家里人以外的人（同学、外公外婆……）写在 art 里，用英文简单说长相，最多 2 个。
- art：英文，写景别、每个人在哪、在做什么、什么表情、要紧的道具各有几个。不要写日记原句、姓氏、学校或公司名字。画面上方约五分之一要空着（天空、墙、树），后面要放台词。
- caption：这一格下面的旁白，用日记的语言（日记是英文就写英文，中文就写中文），尽量用写日记的人自己的说法，一到两句，中文不超过 45 字，英文不超过 26 个词。
- lines：台词 0–2 句，用日记的语言，短：中文不超过 14 字，英文不超过 8 个词。who 写谁说的（西花不说话）。
- 四格里同一个人同一天衣服要一样，除非日记写了换衣服。
- ending：页脚的一句话，日记里收尾的那句最好；没有就留空。
- video：把这四格连成一段 {VIDEO_S} 秒的动画，英文，90–140 个词，按 [0-4s] [4-8s] 这样分段写动作和镜头，从第 1 格的画面接着演。人物用外貌称呼（the girl with round glasses），不用名字。没有字幕、没有画面文字，不说话，只有环境声。

只回 JSON：
{{"panels":[{{"who":[{{"name":"王珂","outfit":"蓝色运动装"}}],"scene":"","place":"","light":"","art":"","caption":"","lines":[{{"who":"妈妈","text":""}}]}}],"ending":"","video":""}}'''
        d = None
        for i in range(2):
            said = self.planner.chat([{'type': 'text', 'text': ask}], step='写分镜')      # 账号用满、没登录：直接报出去，重写也没用
            try:
                d = self.check_board(parse_json(said), ros, scn); break
            except (PlanError, ValueError, KeyError, TypeError, AttributeError) as e:
                self.log('分镜格式不对，重写一次', r['id'], type(e).__name__)
        if not d:
            raise PlanError('AI 没写出能用的分镜，点「再试一次」')
        f.write_text(json.dumps(d, ensure_ascii=False, indent=1))
        return d

    @staticmethod
    def check_board(d, ros, scn):
        """AI 写的东西先对一遍：名字、衣服、场景只认素材库里有的，长度封顶。"""
        ids = {s['id'] for s in scn}; ps = d['panels']
        if len(ps) != 4:
            raise ValueError('不是四格')
        out = []
        for p in ps:
            who = []
            for w in p.get('who') or []:
                c = ros['chars'].get(w.get('name'))
                if c and all(w['name'] != x['name'] for x in who):
                    who.append(dict(name=w['name'], outfit=w.get('outfit') if w.get('outfit') in c['outfits'] else ''))
            art = str(p['art']).strip()
            if not art:
                raise ValueError('有一格没写画面')
            out.append(dict(who=who[:4], scene=p.get('scene') if p.get('scene') in ids else '', place=str(p.get('place') or '')[:300], light=str(p.get('light') or '')[:120],
                            art=art[:1500], caption=str(p.get('caption') or '').strip()[:220],
                            lines=[dict(who=str(x.get('who') or ''), text=str(x['text']).strip()[:60]) for x in (p.get('lines') or [])[:2] if str(x.get('text') or '').strip()]))
        return dict(panels=out, ending=str(d.get('ending') or '').strip()[:160], video=str(d.get('video') or '').strip()[:1400])

    # ---------- 2 画 ----------
    def paint(self, r, n, p, ros, fix=''):
        from animator import LOOK
        f = self.dir(r) / f'raw{n}.jpg'
        if f.exists() and not fix:
            return f
        who = [w['name'] for w in p['who']]; ref = self.anime._ref
        cast = (f'CHARACTERS from the family: exactly {len(who)}: {", ".join(who)}, each appearing ONCE. No strangers except people the SCENE text asks for.\n'
                'Copy each character EXACTLY from the reference images: face, glasses or no glasses, hair, age, build, clothes. Only pose, expression and angle change.\n'
                f'RELATIVE SIZE: follow the line-up reference.\nFIXED FEATURES (Chinese): {ros["notes"][:1500]}') if who else 'No family members are visible in this picture.'
        parts = [{'text': f'''One single illustration (one picture, not a comic page, no panels) for a warm family diary comic, {LOOK[STYLE]}.
SCENE: {p["art"]}
{"PLACE: " + p["place"] if p["place"] and not p["scene"] else ""}
LIGHT: {p["light"] or "natural, fitting the moment"}
{cast}
Expressive, natural acting.
COMPOSITION: 4:3. Keep the top 20 percent of the picture calm and free of faces, hands and important objects, because speech bubbles will be added there later.
Correct anatomy, five fingers. NO text, letters, speech bubbles, borders, watermark.{chr(10) + "FIX these mistakes of the last try: " + fix if fix else ""}'''}]
        if p['scene']:
            parts += [{'text': 'PLACE (use this place, build a new closer camera view of it):'}, ref(p['scene'])]
        for w in p['who']:
            c = ros['chars'][w['name']]
            parts += [{'text': f'CHARACTER {w["name"]}, full body in the clothes for this story:'}, ref(c['outfits'].get(w['outfit']) or c['front'])]
            face = c.get('face') or c.get('side')
            if face:
                parts += [{'text': f'CHARACTER {w["name"]}, close reference:'}, ref(face)]
        if len(who) > 1 and ros.get('lineup'):
            parts += [{'text': 'LINE-UP for relative height ONLY, do not copy arrangement:'}, ref(ros['lineup'])]
        data, usd = self.anime._image(parts, '4:3', r.get('ownerId'))
        with self.lock:
            with open(self.dir(r) / 'usd.txt', 'a') as fh:
                fh.write(f'{usd}\n')
        tmp = self.dir(r) / f'raw{n}.{threading.get_ident()}.tmp'
        try:
            tmp.write_bytes(data); jpg = to_jpeg(tmp, 1600, 2)
        finally:
            tmp.unlink(missing_ok=True)
        f.write_bytes(jpg)
        return f

    def look(self, r, board):
        """看一遍四格：画错的地方、气泡放哪、尾巴指谁。看不了就用默认位置，不耽误出图。"""
        content = [{'type': 'text', 'text': '下面是同一页漫画的四格图和各自的要求。逐格看图回答。'}]
        for n, p in enumerate(board['panels'], 1):
            content += [{'type': 'text', 'text': f'第 {n} 格。应该有的家里人：{"、".join(w["name"] for w in p["who"]) or "没有"}。画面要求：{p["art"]}\n台词：{json.dumps(p["lines"], ensure_ascii=False)}'},
                        {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(to_jpeg(self.dir(r) / f'raw{n}.jpg', 900, 5)).decode()}}]
        content.append({'type': 'text', 'text': '''检查并给气泡选位置。王珂戴细框圆眼镜，王珈不戴眼镜，爸爸妈妈都戴眼镜，西花是黑白边牧。
- bad：只写一眼就看得出的错（少人、多出一个一样的人、多手多脚、眼镜反了、图里有字、要紧的道具没有或悬空、整件事画反了），用英文写怎么改；没有就空字符串。小瑕疵不算。
- bubbles：和台词一一对应、顺序相同。x、y 是气泡中心（0–100，占图宽、图高的百分比），放在空的地方，不挡脸、手和要紧的道具，两个气泡离开至少 35（横向）或 16（纵向）；先说的靠左靠上。mx、my 是说话人嘴巴的位置。
只回 JSON：{"panels":[{"bad":"","bubbles":[{"x":30,"y":12,"mx":40,"my":45}]}]}'''})
        try:
            ps = parse_json(self.planner.chat(content, step='看图'))['panels']
            num = lambda v, a, b, d: min(b, max(a, float(v))) if isinstance(v, (int, float)) else d
            out = []
            for p in ps[:4]:
                bs = [dict(x=num(b.get('x'), 8, 92, 30), y=num(b.get('y'), 6, 90, 12), mx=num(b.get('mx'), 0, 100, 50), my=num(b.get('my'), 0, 100, 45)) for b in p.get('bubbles') or []]
                out.append(dict(bad=str(p.get('bad') or '').strip()[:400], bubbles=bs))
            if len(out) == 4:
                return out
        except (PlanError, ValueError, KeyError, TypeError, AttributeError) as e:
            self.log('没看成图，气泡用默认位置', r['id'], type(e).__name__)
        return [dict(bad='', bubbles=[]) for _ in range(4)]

    # ---------- 3 排版 ----------
    def layout(self, r, board, seen):
        d = self.dir(r)
        spots = [dict(x=28, y=12, mx=40, my=50), dict(x=72, y=14, mx=62, my=50)]
        panels = []
        for n, (p, s) in enumerate(zip(board['panels'], seen), 1):
            bs = [dict((s['bubbles'] + spots[len(s['bubbles']):])[k], text=l['text']) for k, l in enumerate(p['lines'])]
            panels.append(dict(src=(d / f'raw{n}.jpg').as_uri(), bubbles=bs, caption=p['caption']))
        esc = html.escape
        cell = lambda n: f'<div class="art" data-n="{n}"><img src="{esc(panels[n]["src"])}"><svg></svg></div>'
        data = json.dumps([p['bubbles'] for p in panels], ensure_ascii=False).replace('<', '\\u003c')
        head = f'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Fredoka:wght@500;600&family=Nunito:wght@700;800&display=swap"><style>{CSS}</style>'
        foot = f'<script>var B={data};{JS}</script>'
        page = (f'{head}<body class="page"><h1>{esc(r["title"])}</h1><p class="sub">{esc(r["day"])} · {esc(r["author"])}</p><main>'
                + ''.join(f'<div class="p">{cell(n)}<div class="c">{esc(panels[n]["caption"])}</div></div>' for n in range(4))
                + f'</main>{"<footer>" + esc(board["ending"]) + "</footer>" if board["ending"] else ""}{foot}')
        strip = f'{head}<body class="strip">' + ''.join(cell(n) for n in range(4)) + foot
        self.shoot(page, d / 'page.png', 1600, 2200)
        self.shoot(strip, d / 'strip.png', W, H * 4)
        from PIL import Image
        files = []
        with Image.open(d / 'page.png') as im:
            im = im.convert('RGB'); bg = im.getpixel((2, im.height - 2)); bottom = im.height
            while bottom > 400 and im.crop((0, bottom - 8, im.width, bottom)).getcolors(4) == [(im.width * 8, bg)]:     # 去掉下面多出来的空白
                bottom -= 8
            im = im.crop((0, 0, im.width, min(im.height, bottom + 32))); im.save(d / 'page.jpg', quality=88); files.append(dict(name='page.jpg', w=im.width, h=im.height))
        with Image.open(d / 'strip.png') as im:
            for n in range(4):
                im.convert('RGB').crop((0, n * H, W, n * H + H)).save(d / f'p{n + 1}.jpg', quality=88)
                files.append(dict(name=f'p{n + 1}.jpg', w=W, h=H, caption=panels[n]['caption']))
        for f in ('page.png', 'strip.png'):
            (d / f).unlink()
        return files

    @staticmethod
    def shoot(doc, png, w, h):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / 'a.html'; f.write_text(doc, encoding='utf-8'); png.unlink(missing_ok=True)
            cmd = [CHROME, '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check', '--allow-file-access-from-files', f'--user-data-dir={td}/u',
                   f'--window-size={w},{h}', '--virtual-time-budget=12000', f'--screenshot={png}', f.as_uri()]
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:                                      # 截好了图 Chrome 有时不退出：图写完就关掉它
                size = -1
                for _ in range(180):
                    time.sleep(.5)
                    now = png.stat().st_size if png.exists() else -1
                    if p.poll() is not None or (now > 0 and now == size):
                        break
                    size = now
            finally:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(10)
                    except subprocess.TimeoutExpired:
                        p.kill(); p.wait()
            if not png.exists() or not png.stat().st_size:
                raise ValueError('漫画排版没成功，点「再试一次」')

    # ---------- 4 交给网站 ----------
    def deliver(self, r, name):
        f = self.dir(r) / name
        try:
            a = self.post(f'{self.site}/api/ingest/diary/upload', headers={'Authorization': 'Bearer ' + self.key}, timeout=60,
                          json=dict(id=r['id'], rev=r['rev'], name=name, size=f.stat().st_size))
            if a.status_code == 410:
                raise Gone()
            if a.status_code != 200:
                raise Later(f'家庭网站没收（{a.status_code}）')
            a = a.json()
            b = self.put(a['url'], data=f.read_bytes(), headers={'Content-Type': a['contentType']}, timeout=600)
            if b.status_code not in (200, 201, 204):
                raise Later(f'图片存储没收（{b.status_code}）')
            return a['key']
        except requests.RequestException as e:
            raise Later(f'连不上家庭网站（{type(e).__name__}）')

    def shown(self, r):
        """做好的这一刻开始算一周。"""
        return dict(frameUntil=time.time() + WEEK)

    def draw(self, r):
        self._set(r, status='drawing', claimedAt=time.time(), error=None)
        self.log('开始画', r['id'])
        ros, scn = self.cast()
        board = self.storyboard(r, ros, scn); d = self.dir(r)
        if not all((d / f'raw{n}.jpg').exists() for n in range(1, 5)) and self.anime.account_out(r.get('ownerId')) and (why := self.reach()):
            self.log('现在画不了', r['id'], why[:120])
            raise Later('家里的 Mac 现在没连上公司网络，连上后自动接着画')
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(lambda x: self.paint(r, x[0], x[1], ros), enumerate(board['panels'], 1)))
        sf = d / 'seen.json'
        if sf.exists():
            seen = json.loads(sf.read_text())
        else:
            seen = self.look(r, board)
            bad = [(n, board['panels'][n - 1], s['bad']) for n, s in enumerate(seen, 1) if s['bad']]
            if bad:
                self.log('有画错的，重画', r['id'], [n for n, _, _ in bad])
                try:
                    with ThreadPoolExecutor(4) as ex:
                        list(ex.map(lambda x: self.paint(r, x[0], x[1], ros, x[2]), bad))
                    seen = self.look(r, board)
                except PlanError as e:                # 重画没成：第一版照样能用
                    self.log('重画没成，用第一版', r['id'], str(e)[:100])
            sf.write_text(json.dumps(seen, ensure_ascii=False))
        files = self.layout(r, board, seen)
        for f in files:
            f['key'] = self.deliver(r, f['name'])
        self._set(r, status='done', images=json.dumps(files, ensure_ascii=False), storyboard=json.dumps(board, ensure_ascii=False), error=None, **self.shown(r))
        usd = sum(float(x) for x in (d / 'usd.txt').read_text().split()) if (d / 'usd.txt').exists() else 0
        self.log('画好了', r['id'], f'${usd:.2f}')

    # ---------- 5 视频（Muse，一次性，不用人改） ----------
    def video(self, r):
        d = self.dir(r); raw = d / 'muse.mp4'
        if not r['museId']:
            board = json.loads((d / 'storyboard.json').read_text()) if (d / 'storyboard.json').exists() else None
            if not board or not (d / 'raw1.jpg').exists():
                raise ValueError('这篇的底稿不在 Mac 上了，点「重新画」再做视频')
            prompt = ('Hand-drawn 2D animated family short, exactly the drawing style, people, clothes and place of the first-frame image; everyone keeps the same face, glasses, hair and clothes throughout. '
                      + board['video'] + ' Natural ambient sound only, no speech, no on-screen text or subtitles.')
            rid, err, _ = self.muse.submit('', '', dict(duration=VIDEO_S, ratio='4:3', label='日记漫画的视频'), prompt, '4:3', [(d / 'raw1.jpg').read_bytes()])
            if err:
                raise ValueError(err)
            self._set(r, videoStatus='making', museId=rid, videoError=None)
            self.log('视频交给 Muse', r['id'], rid)
            return
        if not raw.exists():
            s = self.muse.check('', '', 'museapp', r['museId'])
            if s['status'] == 'running':
                return
            if s['status'] != 'done':
                raise ValueError(s.get('error') or 'Muse 没做成')
            try:
                g = self.get(s['video_url'], timeout=600); g.raise_for_status()
            except requests.RequestException as e:
                raise Later(f'视频没下载成（{type(e).__name__}）')
            raw.write_bytes(g.content)
        out = d / 'video.mp4'                         # 相框是安卓 6 的老浏览器：H.264 main、yuv420p、边下边放
        q = subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-i', str(raw), '-vf', "scale='min(1280,iw)':-2", '-c:v', 'libx264', '-profile:v', 'main', '-level', '3.1', '-pix_fmt', 'yuv420p',
                            '-crf', '22', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', str(out)], capture_output=True, text=True, timeout=900)
        if q.returncode or not out.exists():
            raw.unlink(missing_ok=True)
            raise ValueError('Muse 交回的视频打不开')
        key = self.deliver(r, 'video.mp4')
        self._set(r, videoStatus='done', videoKey=key, videoError=None, **self.shown(r))
        self.log('视频做好了', r['id'])

    # ---------- 6 存到素材库 ----------
    def save(self, r):
        import _library as lib
        mine = self.owned(r['ownerId']); d = self.dir(r)
        todo = [('image', 'page.jpg', '漫画')] + ([('video', 'video.mp4', '视频')] if r['videoKey'] else [])
        if not all((d / f).exists() for _, f, _ in todo):
            raise ValueError('文件已经不在 Mac 上了')
        folder = lib.section(mine, '成品/动画')
        for kind, f, tag in todo:
            a = lib._insert(mine, kind, lib._name(f'{r["title"][:60]} {tag}'), folder, 'pending', ext=f[-3:], source=f'日记 {r["day"]}', todo=dict(op='diary', art=r['id'], rev=r['rev'], name=f))
            self.library.one(a['id'], self.db.q('SELECT todo FROM MyVideoAsset WHERE id=?', [a['id']])[0][0]['todo'])
            got = lib.get_asset(mine, a['id'])
            if got['status'] != 'ready':
                raise ValueError(got.get('error') or '素材库没收')
        self._set(r, saveStatus='saved', saveError=None)
        self.log('存进素材库', r['id'], len(todo))


CSS = '''*{box-sizing:border-box}body{margin:0;background:#EAF4EE;color:#2A3646;font:700 25px/1.4 Nunito,"PingFang SC",sans-serif}
.page{width:1600px;padding:38px 40px 34px}h1{font:600 50px/1.15 Fredoka,"PingFang SC",sans-serif;margin:0 0 6px}.sub{margin:0 0 22px;color:#55647A}
main{display:grid;grid-template-columns:1fr 1fr;gap:24px}.p{display:flex;flex-direction:column;background:#FDFCF8;border:4px solid #2A3646;border-radius:20px;overflow:hidden}
.art{position:relative;width:100%;aspect-ratio:4/3;overflow:hidden}.art img{display:block;width:100%;height:100%;object-fit:cover}
.art svg{position:absolute;left:0;top:0;width:100%;height:100%;overflow:visible}.art path{fill:#fff;stroke:#2A3646;stroke-linejoin:round}
.strip{width:1200px}.strip .art{width:1200px;height:900px}
.c{flex:1;padding:14px 20px 16px;min-height:96px;display:flex;align-items:center;border-top:4px solid #2A3646}
.b{position:absolute;background:#fff;border:solid #2A3646;font-family:Fredoka,"PingFang SC",sans-serif;font-weight:600;line-height:1.2;text-align:center;width:max-content}
footer{margin-top:20px;color:#55647A;text-align:center}'''

# 单格图只给相框的四宫格用，一格很小，所以气泡的字先试放大 1.45 倍，会互相挤下去、压到说话人的脸，就一档一档缩小。
# 气泡：先按字量出大小，压在画面里、互不重叠，再画一条指向说话人嘴边的尾巴（盖住气泡那一小段边框）
JS = '''document.fonts.ready.then(function(){document.querySelectorAll('.art').forEach(function(a){
var W=a.clientWidth,H=a.clientHeight,k=1,svg=a.querySelector('svg'),bs=B[a.dataset.n],strip=document.body.className=='strip',sizes=strip?[1.45,1.25,1.05,.9]:[1,.9],put=[];
function place(m){k=W/750*m;var done=[],low=false,g=14*k;put.forEach(function(e){e.remove();});put=[];
bs.forEach(function(b){var e=document.createElement('div');e.className='b';e.textContent=b.text;put.push(e);
e.style.cssText='font-size:'+30*k+'px;padding:'+9*k+'px '+22*k+'px;border-width:'+3.5*k+'px;border-radius:'+32*k+'px;max-width:'+W*(strip?.62:.52)+'px';a.insertBefore(e,svg);
var w=e.offsetWidth,h=e.offsetHeight,x=Math.max(g,Math.min(W-w-g,b.x/100*W-w/2)),y=Math.max(g,Math.min(H-h-g,b.y/100*H-h/2));
done.forEach(function(o){if(x<o.x+o.w+g&&o.x<x+w+g&&y<o.y+o.h+g&&o.y<y+h+g){
if(o.x+o.w+g+w+g<=W)x=o.x+o.w+g;else if(o.x-g-w>=g)x=o.x-g-w;else if(o.y==done[0].y&&done.length==1&&o.w+w+3*g<=W){o.x=b.x>=o.bx?g:W-g-o.w;o.e.style.left=o.x+'px';x=b.x>=o.bx?o.x+o.w+g:o.x-g-w;}
else{y=o.y+o.h+g*2.2;low=true;}}});
if(y+h>Math.max(H*.3,(b.my/100-.05)*H)&&b.my/100*H>y)low=true;
done.push({x:x,y:y,w:w,h:h,b:b,bx:b.x,e:e});e.style.left=x+'px';e.style.top=y+'px';});
return low?null:done;}
var out=null;for(var i=0;i<sizes.length&&!out;i++)out=place(sizes[i]);
if(!out){place(sizes[sizes.length-1]);out=put.map(function(e,i){return{x:e.offsetLeft,y:e.offsetTop,w:e.offsetWidth,h:e.offsetHeight,b:bs[i]};});}
out.forEach(function(o){var x=o.x,y=o.y,w=o.w,h=o.h,mx=o.b.mx/100*W,my=o.b.my/100*H,up=my<y+h/2,ey=up?y+4*k:y+h-4*k,c=Math.max(x+34*k,Math.min(x+w-34*k,mx)),dx=mx-c,dy=my-ey,L=Math.sqrt(dx*dx+dy*dy)||1,
t=Math.min(46*k,L*.6),tx=c+dx/L*t,ty=ey+(up?-1:1)*Math.max(22*k,Math.abs(dy/L*t)),p=document.createElementNS('http://www.w3.org/2000/svg','path');
p.setAttribute('d','M'+(c-12*k)+' '+ey+'L'+tx+' '+ty+'L'+(c+12*k)+' '+ey);p.setAttribute('stroke-width',3.5*k);svg.appendChild(p);});});});'''

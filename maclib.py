"""素材库的 Mac 端：保管原文件（library/<id>.<ext>），处理 todo 列里要 Mac 动手的事。
op：fetch=把分块上传的文件取下来；job=从生成结果复制；publish=临时传一份给手机看；purge=彻底删除。
文件先写临时名再改名；处理失败写明原因，不会一直转圈。
"""
import base64, json, re, shutil, subprocess, tempfile, time
from pathlib import Path

import _library as lib
from pipeline import ffmpeg_bin, frame_at, last_frame, probe

MIME = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png', 'webp': 'image/webp', 'gif': 'image/gif', 'heic': 'image/heic',
        'mp4': 'video/mp4', 'm4v': 'video/mp4', 'mov': 'video/quicktime', 'webm': 'video/webm',
        'mp3': 'audio/mpeg', 'wav': 'audio/wav', 'm4a': 'audio/mp4', 'aac': 'audio/aac', 'ogg': 'audio/ogg', 'flac': 'audio/flac'}
# 其他类型一律按下载处理，不让浏览器当网页打开
mime = lambda ext: MIME.get(ext or '', 'application/octet-stream')


def to_jpeg(src, edge, q=3):
    """任何图片 → JPEG 字节（最长边 edge）。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / 'o.jpg'
        r = subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-i', str(src), '-frames:v', '1', '-update', '1', '-vf',
                            f"scale='if(gt(iw,ih),min({edge},iw),-2)':'if(gt(iw,ih),-2,min({edge},ih))'", '-pix_fmt', 'yuvj420p', '-q:v', str(q), str(out)],
                           capture_output=True, text=True, timeout=120)
        if r.returncode or not out.exists():
            raise ValueError('这张图打不开，可能已损坏或格式不支持')
        return out.read_bytes()


class MacLibrary:
    def __init__(self, db, root, get, blob=None, find_job=None, log=print, drop=lambda urls: None):
        """get(url)->字节（分块）；blob：传给手机看的临时文件；find_job(where, id)->任务；drop(urls) 删掉用完的分块。"""
        self.drop = drop
        self.db, self.root, self.get, self.blob, self.find_job, self.log = db, Path(root), get, blob, find_job, log
        self.root.mkdir(parents=True, exist_ok=True)
        self.diary_dir = self.root.parent / 'outputs' / 'diary'

    def path(self, a):
        if not re.fullmatch(r'[a-f0-9]{16}', a['id']) or not re.fullmatch(r'[a-z0-9]{1,8}', a.get('ext') or ''):
            raise ValueError('素材记录不对')
        return self.root / f'{a["id"]}.{a["ext"]}'

    # ---- 生成视频时取素材 ----
    def _file(self, aid):
        a = lib.get_asset(self.db, aid); f = self.path(a)
        if not f.exists():
            raise ValueError(f'素材「{a["name"]}」的原文件不在这台 Mac 上')
        return a, f

    def photo(self, aid, frame='first'):
        a, f = self._file(aid)
        if a['kind'] == 'image':
            return to_jpeg(f, 1600)
        b = last_frame(f) if frame == 'last' else frame_at(f, 0, 1600)
        if not b:
            raise ValueError(f'素材「{a["name"]}」取不到画面')
        return b

    def audio(self, aid):
        a, f = self._file(aid)
        return f.read_bytes(), a['ext']

    def skill(self, aid):
        a = lib.get_asset(self.db, aid)
        return a['name'], a['text'] or ''

    # ---- 处理 todo ----
    def tick(self):
        rows, _ = self.db.q('SELECT id, todo FROM MyVideoAsset WHERE todo IS NOT NULL ORDER BY updated LIMIT 5', [])
        for r in rows:
            self.one(r['id'], r['todo'])
        return len(rows)

    def one(self, aid, raw):
        a = lib.get_asset(self.db, aid, alive=False); td = json.loads(raw)
        try:
            getattr(self, '_op_' + td['op'])(a, td, raw)
        except Exception as e:
            why = str(e) if isinstance(e, (ValueError, LookupError)) else f'{type(e).__name__}: {e}'
            self.log('素材处理失败', aid, td.get('op'), why[:160])
            # 换文件、取原文件失败时旧文件还在，素材仍可用；新素材才算失败
            st = 'ready' if a['status'] == 'ready' else 'failed'
            self._done(aid, raw, 'status=?, error=?', [st, why[:200]])

    def _done(self, aid, raw, sets, args):
        """只清掉自己处理的那条 todo：处理期间用户又提了新的就留着下一轮做。"""
        self.db.q(f'UPDATE MyVideoAsset SET {sets}, todo=NULL, updated=? WHERE id=? AND todo=?', args + [time.time(), aid, raw])

    def _op_fetch(self, a, td, raw):
        tmp = self.root / f'{a["id"]}.{td["ext"]}.part'
        try:
            with open(tmp, 'wb') as fh:
                for u in td['parts']:
                    fh.write(self.get(u))
            if td.get('size') and tmp.stat().st_size != td['size']:
                raise ValueError('上传不完整，请重新上传')
            self._install(a, td['ext'], tmp, raw)
        finally:
            tmp.unlink(missing_ok=True)
        try:
            self.drop(td['parts'])   # 处理成功才删分块；云端没删掉的 1 天后自动过期
        except Exception:
            pass

    def _op_job(self, a, td, raw):
        job = self.find_job(td['where'], td['job'])
        if not job:
            raise ValueError('找不到原来的任务')
        t = job['tasks'][td['n']]; seg = td.get('seg')
        src = Path((t['hd'][td['hd']] if td.get('hd') is not None else t if seg is None else t['segs'][seg]).get('local') or '')
        if not src.is_file():
            raise ValueError('这段视频的文件已经不在 Mac 上了')
        tmp = self.root / f'{a["id"]}.mp4.part'
        try:
            shutil.copyfile(src, tmp); self._install(a, 'mp4', tmp, raw)
        finally:
            tmp.unlink(missing_ok=True)

    def _op_plate(self, a, td, raw):
        job = self.find_job(td['where'], td['job'])
        f = job and (job['params'].get('plates') or {}).get(td['loc'])
        v = f and f.get('v') and f['v'][min(int(f.get('pick') or 0), len(f['v']) - 1)]
        src = Path((v or {}).get('local') or '')
        if not src.is_file():
            raise ValueError('这张场景图已经不在 Mac 上了')
        tmp = self.root / f'{a["id"]}.jpg.part'
        try:
            shutil.copyfile(src, tmp); self._install(a, 'jpg', tmp, raw)
        finally:
            tmp.unlink(missing_ok=True)

    def _op_diary(self, a, td, raw):
        """日记漫画、视频：文件是 diary.py 做的，在 outputs/diary/ 里，复制一份进素材库。"""
        if not re.fullmatch(r'[A-Za-z0-9_]+', str(td['art'])) or td['name'] not in ('page.jpg', 'video.mp4'):
            raise ValueError('日记文件不对')
        src = self.diary_dir / f'{td["art"]}-{int(td["rev"])}' / td['name']
        if not src.is_file():
            raise ValueError('这个文件已经不在 Mac 上了')
        tmp = self.root / f'{a["id"]}.{a["ext"]}.part'
        try:
            shutil.copyfile(src, tmp); self._install(a, a['ext'], tmp, raw)
        finally:
            tmp.unlink(missing_ok=True)

    def _install(self, a, ext, tmp, raw):
        info = self.inspect(a['kind'], tmp)
        old, new = self.path(a), self.path(dict(a, ext=ext))
        tmp.replace(new)
        self._done(a['id'], raw, "status='ready', error=NULL, ext=?, size=?, w=?, h=?, dur=?, thumb=?, url=NULL, url_exp=NULL",
                   [ext, new.stat().st_size, info['w'], info['h'], info['dur'], info['thumb']])
        if old != new:
            old.unlink(missing_ok=True)
        self._unpublish(a)   # 原件换了：云端旧副本作废

    def inspect(self, kind, f):
        """读尺寸、时长，做一张小缩略图；打不开就报错，不收坏文件。"""
        out = dict(w=None, h=None, dur=None, thumb=None)
        if kind not in ('image', 'video', 'audio'):
            return out
        p = probe(f)
        if kind == 'audio':
            if not p['audio']:
                raise ValueError('这个文件里没有声音，或格式不支持')
            return dict(out, dur=p['dur'])
        if not p['w'] or (kind == 'video' and not p['dur']):
            raise ValueError('文件打不开，可能已损坏或格式不支持')
        pic = to_jpeg(f, 360, 6) if kind == 'image' else frame_at(f, min(1, p['dur'] / 2), 360)
        return dict(w=p['w'], h=p['h'], dur=p['dur'] if kind == 'video' else None,
                    thumb='data:image/jpeg;base64,' + base64.b64encode(pic).decode() if pic else None)

    def _op_publish(self, a, td, raw):
        if not self.blob:
            raise ValueError('没有配置云端临时存储')
        url = self.blob.put(f'myvideo/lib/{a.get("owner") or "shared"}/{a["id"]}.{a["ext"]}', self.path(a).read_bytes(), mime(a['ext']))
        self._done(a['id'], raw, 'url=?, url_exp=?, error=NULL', [url, time.time() + lib.OPEN_TTL_S])

    def _op_purge(self, a, td, raw):
        if a.get('deleted') is None:   # 等待期间被恢复了：不删
            return self._done(a['id'], raw, 'error=error', [])
        self.path(a).unlink(missing_ok=True)
        self._unpublish(a)
        self.db.q('DELETE FROM MyVideoAsset WHERE id=?', [a['id']])

    def _unpublish(self, a):
        if a.get('url') and self.blob:
            try:
                self.blob.delete([a['url']])
            except Exception as e:
                self.log('云端旧副本没删掉', a['id'], type(e).__name__)

    def cleanup(self):
        """回收站满 30 天的彻底删除。"""
        rows, _ = self.db.q('SELECT id FROM MyVideoAsset WHERE deleted IS NOT NULL AND deleted<? AND todo IS NULL', [time.time() - lib.TRASH_DAYS * 86400])
        for r in rows:
            lib.purge_asset(self.db, r['id'])

    def loop(self, stop=None, poll_s=4):
        last = 0; ready = False
        while not (stop and stop.is_set()):
            try:
                if not ready:
                    lib.ensure_schema(self.db); ready = True
                if time.time() - last > 3600:
                    self.cleanup(); last = time.time()
                if self.tick():
                    continue
            except Exception as e:
                self.log('素材库检查出错', type(e).__name__, str(e)[:160])
            time.sleep(poll_s)

"""单段重做的 Mac 端（worker 调用）：生成新版本 → 用选中的版本重新拼成片 → 配乐 → 发布 → 有新版本就再做一次 AI 复核。

接缝怎么锁住：
- 重新生成：首帧 = 上一段（选中版本）的最后一帧，末帧 = 下一段（选中版本）的第一帧，前后两段都不用动；
  第一段的首帧取原片第一帧；最后一段原来落在照片上的，末帧取原片最后一帧，否则自由结尾。
- Seedance 只改几秒：把原片交给它，只改指定的几秒，输出和原片一样长。
防扣费：提交前写 submitting，拿到任务 ID 立刻写回；提交失败不重试；重启后没有 ID 的 submitting 标 unknown。
"""
import time, uuid
from pathlib import Path

from _redo import BUSY, ensure_takes, picked
from _core import TOOLS, DEFAULT_MUSIC
from pipeline import frame_at, last_frame, mix_music, nearest_ratio, probe, stitch

SEG_TIMEOUT_S = 90 * 60
ERROR_TIMEOUT_S = 24 * 3600


class Redo:
    def __init__(self, *, base, token, submit, check, get, planner, publish, outdir, share=None, unshare=None,
                 log=print, check_s=15, sleep=time.sleep):
        """share(字节)->公网链接（Seedance 只改几秒时要把原片交给它）；unshare(链接) 用完删掉。"""
        self.base, self.token, self.submit, self.check, self.get = base, token, submit, check, get
        self.planner, self.publish, self.out = planner, publish, Path(outdir)
        self.share, self.unshare, self.log, self.check_s, self.sleep = share, unshare, log, check_s, sleep

    def run(self, job, save):
        for t in job['tasks']:
            if t.get('status') != 'done' or not t.get('segs'):
                continue
            todo = [(i, s, tk) for i, s in enumerate(t['segs']) for tk in s.get('takes') or [] if tk['status'] in BUSY]
            if not todo and not t.get('restitch'):
                continue
            ensure_takes(t)
            gone = [i + 1 for i, s in enumerate(t['segs']) if not Path((picked(s) or {}).get('local') or '/nonexistent').is_file()]
            if gone:   # 没有原分段就拼不回去：一分钱都不花，直接说明
                why = f'第 {"、".join(map(str, gone))} 段的文件已经不在 Mac 上了（超过 30 天或是旧任务），没法只换一段'
                for _, _, tk in todo:
                    if tk['status'] == 'queued':
                        tk.update(status='failed', error=why + '；没有提交、没有扣费')
                t['restitch'] = False; t['redo_error'] = why; save()
                continue
            t.pop('redo_error', None)
            new = False
            for i, s, tk in todo:
                if tk['status'] == 'submitting' and not tk.get('task_id'):
                    tk.update(status='unknown', error='提交途中 Mac 程序中断，是否已建任务未知；为防重复扣费不再重提')
                if tk['status'] == 'queued':
                    self._submit(job, t, i, s, tk, save)
                if tk['status'] == 'running':
                    self._wait(job, t, i, tk, save)
                if tk['status'] == 'done':
                    s['pick'] = tk['k']; t['restitch'] = True; new = True
                self._preview(t, s)
                t['usd_redo'] = round(sum(float(x.get('usd') or 0) for x in t['segs'] for x in x.get('takes', [])[1:]), 4)
                save()
            for s in t['segs']:
                self._preview(t, s)
            if t.get('restitch'):
                self._restitch(job, t)
                save()
                if new:
                    self._review(job, t)
                    save()

    # ---- 生成一个新版本 ----
    def _submit(self, job, t, i, s, tk, save):
        segs = t['segs']; cur = picked(s)['local']
        prev = picked(segs[i - 1])['local'] if i > 0 else None
        nxt = picked(segs[i + 1])['local'] if i + 1 < len(segs) else None
        tool = tk['tool']
        try:
            if tk['mode'] == 'seedance_edit':
                if not self.share:
                    raise ValueError('没有配置云端临时存储，不能把原片交给 Seedance')
                url = self.share(Path(cur).read_bytes())
                if not str(url).startswith('https://'):
                    if self.unshare:
                        self.unshare(url)
                    raise ValueError('没有云端临时存储，不能把原片交给 Seedance')
                tk['ref_url'] = url
                prompt = (f'只修改视频1的第 {tk["start"]:g} 到 {tk["end"]:g} 秒：{tk["note"]}。'
                          '其余时间的画面、人物、动作、镜头运动、光线和画风与视频1完全一致，前后逐帧连贯。')
                imgs, ratio = [], 'adaptive'
                sub = dict(duration=-1, ref_video=tk['ref_url'], resolution=tk['res'])
            else:
                first = last_frame(prev) if prev else frame_at(cur, 0, 1600)
                last = frame_at(nxt, 0, 1600) if nxt else (last_frame(cur) if s.get('last') is not None else None)
                imgs = [first] + ([last] if last else [])
                seg = dict(key='redo', i=i, first=0, last=1 if last else None, duration=tk['dur'],
                           beat=(s.get('beat') or '') + f'\n修改要求（用户看过成片后写的，优先照做）：{tk["note"]}')
                ppl = any(p.get('people') for p in (job['params'].get('storyboard') or {}).get('photos') or [])
                anchors = [dict(i=1, caption='首帧：上一段的结尾画面' if prev else '首帧：这一段原来的开头画面', people=ppl),
                           dict(i=2, caption='末帧：下一段的开头画面' if nxt else '末帧：这一段原来的结尾画面', people=ppl)]
                sb = dict((job['params'].get('storyboard') or {}), photos=anchors[:len(imgs)])
                prompts, _ = self.planner.compile(job['prompt'], sb, tool, [seg], imgs, 'silent')
                prompt = prompts['redo']
                ratio = 'auto' if tool == 'veo' else nearest_ratio(first)
                sub = dict(duration=tk['dur'], resolution=tk['res'] if TOOLS[tool]['res'] else '1080p')
        except Exception as e:   # 还没提交，不花视频的钱
            tk.update(status='failed', error=f'准备时出错，没有提交、没有扣视频费：{str(e)[:160]}'); self._drop_ref(tk); return
        tk['prompt'] = prompt
        task = dict(tool=tool, name=TOOLS[tool]['name'], n=t.get('n', 1), seg=i, ratio=ratio, audio=False, **sub)
        tk['status'] = 'submitting'; save()   # 先写库再提交
        try:
            tid, err, _ = self.submit(self.base, self.token, task, prompt, ratio, imgs)
        except Exception as e:
            tk.update(status='unknown', error=f'提交时网络出错，是否已建任务未知：{type(e).__name__}'); save(); return
        if tid:
            tk.update(status='running', task_id=tid, submitted_at=time.time())
        else:
            tk.update(status='failed', error=err); self._drop_ref(tk)
        save()

    def _wait(self, job, t, i, tk, save):
        errs = 0
        while True:
            try:
                r = self.check(self.base, self.token, tk['tool'], tk['task_id'])
            except Exception as e:
                errs += 1
                if time.time() - tk.get('submitted_at', time.time()) > ERROR_TIMEOUT_S:
                    tk.update(status='unknown', error=f'查询连续 24 小时出错，请到 Compass 核对：{str(e)[:100]}'); return
                if errs in (3, 21):
                    tk['warn'] = '查询暂时出错，正在自动重试（已提交，不会重复扣费）'; save()
                self.sleep(self.check_s * (20 if errs > 20 else 1)); continue
            if r['status'] == 'running':
                if time.time() - tk.get('submitted_at', time.time()) > SEG_TIMEOUT_S:
                    tk.update(status='unknown', error='生成超过 90 分钟仍未完成，请到 Compass 核对'); return
                self.sleep(self.check_s); continue
            tk['usd'] = r.get('usd'); tk.pop('warn', None)
            if r['status'] == 'failed':
                tk.update(status='failed', error=r.get('error') or '生成失败'); self._drop_ref(tk); return
            f = self.out / f'{job["id"]}_{t["tool"]}_{t.get("n", 1)}_seg{i + 1}_take{tk["k"] + 1}.mp4'
            try:
                part = f.with_suffix('.part'); part.write_bytes(self.get(r['video_url']))
                info = probe(part)
                if not info['dur']:
                    raise RuntimeError('下载到的不是视频')
                part.replace(f)
            except Exception as e:
                errs += 1
                if errs > 30:
                    tk.update(status='unknown', error=f'视频已生成并计费，但一直下载不下来：{str(e)[:100]}'); return
                self.sleep(self.check_s); continue
            tk.update(status='done', local=str(f), dur=round(info['dur'], 2), finished_at=time.time())
            self._drop_ref(tk)
            return

    def _drop_ref(self, tk):
        if tk.get('ref_url') and self.unshare:
            try:
                self.unshare(tk.pop('ref_url'))
            except Exception:
                pass

    def _preview(self, t, s):
        """每个版本都给一个能在手机上看的链接（7 天）。"""
        for tk in s.get('takes') or []:
            if tk['status'] == 'done' and not tk.get('url') and tk.get('local') and Path(tk['local']).is_file():
                try:
                    tk['url'] = self.publish(dict(t), Path(tk['local']), None)
                    tk.setdefault('dur', round(probe(tk['local'])['dur'] or 0, 2))
                except Exception as e:
                    self.log('版本预览上传失败', Path(tk['local']).name, str(e)[:100])

    # ---- 用选中的版本重新拼成片 ----
    def _restitch(self, job, t):
        jid = job['id']; final = Path(t.get('local') or self.out / f'{jid}_{t["tool"]}_{t.get("n", 1)}.mp4')
        tmp = final.with_name(final.stem + '_redo.mp4'); tmp2 = final.with_name(final.stem + '_redo2.mp4')
        try:
            stitch([picked(s)['local'] for s in t['segs']], tmp, audio=t.get('audio', False))
            if t.get('music') == 'ok':
                found = sorted(self.out.glob(f'{jid}_music.*'))
                if found:
                    data, ext = found[0].read_bytes(), found[0].suffix[1:]
                else:   # 旧任务没有留配乐：再生成一首
                    data, ext = self.planner.music(job['params'].get('music') or DEFAULT_MUSIC, probe(tmp)['dur'] or 20)
                    (self.out / f'{jid}_music.{ext}').write_bytes(data)
                t['music_file'] = True
                mix_music(tmp, data, ext, tmp2); tmp2.replace(tmp)
            tmp.replace(final)
            url = self.publish(t, final, None)
            if url.startswith('/outputs/'):   # 本机链接不变，浏览器会用旧缓存
                url += f'?v={int(time.time())}'
            info = probe(final)
            t.update(video=url, local=str(final), actual_duration=round(info['dur'], 1) if info['dur'] else None,
                     restitch=False, redo_error=None)
        except Exception as e:
            t['redo_error'] = f'新版本已生成，但重新拼接出错：{str(e)[:160]}（版本都还在，可以再点一次“用这个版本”）'
            self.log('重新拼接失败', jid, str(e)[:200])
        finally:
            tmp.unlink(missing_ok=True); tmp2.unlink(missing_ok=True)

    def _review(self, job, t):
        try:
            segs = [dict(s, local=picked(s)['local'], duration=picked(s).get('dur') or s['duration']) for s in t['segs']]
            t['review'] = self.planner.review(t['local'], job['prompt'], job['params'].get('storyboard'), segs, None)
        except Exception as e:
            t['review'] = dict(error=str(e)[:200])


def share_with(blob):
    return lambda data: blob.put(f'myvideo/ref/{uuid.uuid4().hex}.mp4', data, 'video/mp4', ttl_days=1)

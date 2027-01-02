"""单段重做的 Mac 端（worker 调用）：（可选）先按复核问题写好新提示词给用户看 → 生成新版本 → 用选中的版本重新拼成片 → 配乐 → 发布 → 有新版本就再做一次 AI 复核。

接缝怎么锁住：
- 重新生成：首帧 = 上一段（选中版本）的最后一帧，末帧 = 下一段（选中版本）的第一帧，前后两段都不用动；
  第一段的首帧取原片第一帧；最后一段原来落在照片上的，末帧取原片最后一帧，否则自由结尾。
- Seedance 只改几秒：把原片交给它，只改指定的几秒，输出和原片一样长。
防扣费：提交前写 submitting，拿到任务 ID 立刻写回；提交失败不重试；重启后没有 ID 的 submitting 标 unknown。
"""
import shutil, time, uuid
from pathlib import Path

from _compass import is_draft
from _redo import BUSY, MODES, PROMPT_MAX, ensure_takes, picked, prompt_of
from _core import TOOLS, DEFAULT_MUSIC, locks_end
import _framing
import _hero
import skillbook
from pipeline import keeps_sound, cut_seams, frame_at, framed, last_frame, has_voice, mix_music, probe, stitch

SEG_TIMEOUT_S = 90 * 60
ERROR_TIMEOUT_S = 24 * 3600


class NoUse(Exception):
    """选中的问题都不是改文字能解决的：不提交，免得白花钱。"""


class Redo:
    def __init__(self, *, base, token, submit, check, get, planner, publish, outdir, share=None, unshare=None, skills_of=lambda: [],
                 log=print, check_s=15, sleep=time.sleep, learn=lambda fn: None, hints=lambda tool, mode=None: ''):
        """share(字节)->公网链接（Seedance 只改几秒时要把原片交给它）；unshare(链接) 用完删掉。"""
        self.skills_of = skills_of   # 用户从素材库选的 skill，重做时也要带上
        self.base, self.token, self.submit, self.check, self.get = base, token, submit, check, get
        self.planner, self.publish, self.out = planner, publish, Path(outdir)
        self.share, self.unshare, self.log, self.check_s, self.sleep = share, unshare, log, check_s, sleep
        self.learn, self.hints = learn, hints   # 经验库：记下这次复核和改法；写提示词时带上以前的经验

    def run(self, job, save):
        self.jid = job['id']
        for t in job['tasks']:
            if t.get('status') != 'done' or not t.get('segs'):
                continue
            todo = [(i, s, tk) for i, s in enumerate(t['segs']) for tk in s.get('takes') or [] if tk['status'] in BUSY]
            fix = t.get('fix') if (t.get('fix') or {}).get('status') in ('queued', 'writing') else None
            if not todo and not t.get('restitch') and not fix:
                if t.get('review_due'):   # 新成片拼好了、复核没做完就重启：补上，整单状态要按新成片的结论定
                    ensure_takes(t); self._review(job, t); save()
                continue
            ensure_takes(t); self._keep_original(t)
            gone = [i + 1 for i, s in enumerate(t['segs']) if not Path((picked(s) or {}).get('local') or '/nonexistent').is_file()]
            if gone:   # 没有原分段就拼不回去：一分钱都不花，直接说明
                why = f'第 {"、".join(map(str, gone))} 段的文件已经不在 Mac 上了（超过 30 天或是旧任务），没法只换一段'
                for _, _, tk in todo:
                    if tk['status'] == 'queued':
                        tk.update(status='failed', error=why + '；没有提交、没有扣费')
                if fix:
                    fix.update(status='failed', error=why)
                t['restitch'] = False; t['redo_error'] = why; save()
                continue
            if fix:
                self._write_prompts(job, t, fix, save)
                if not todo and not t.get('restitch'):
                    continue
            t.pop('redo_error', None)
            new = bool(t.get('review_due'))
            for i, s, tk in todo:   # 互不相干的段（Muse：每段都从自己的照片开始）一起交出去，不用一段做完才交下一段
                if tk['status'] == 'queued' and self._alone(t, i, tk):
                    self._submit(job, t, i, s, tk, save)
            for i, s, tk in todo:
                if tk['status'] == 'submitting' and not tk.get('task_id'):
                    tk.update(status='unknown', error='提交途中 Mac 程序中断，是否已建任务未知；为防重复扣费不再重提')
                if tk['status'] == 'queued':
                    self._submit(job, t, i, s, tk, save)
                if tk['status'] == 'running':
                    self._wait(tk, self.out / f'{job["id"]}_{t["tool"]}_{t.get("n", 1)}_seg{i + 1}_take{tk["k"] + 1}.mp4', save)
                if tk['status'] == 'done':
                    s['pick'] = tk['k']; t['restitch'] = True; new = t['review_due'] = True
                    if tk.get('ratio') and len(t['segs']) == len((t.get('last_redo') or {}).get('parts') or []):
                        t['ratio'] = tk['ratio']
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

    @staticmethod
    def _alone(t, i, tk):
        """这一段重做时用不到前后段的新画面：模型不收结尾画面，而且开头就是自己的那张照片。"""
        first = t['segs'][i].get('first')
        return tk['mode'] != 'seedance_edit' and not locks_end(tk['tool']) and isinstance(first, int) and not isinstance(first, bool) and (i == 0 or t['segs'][i - 1].get('last') != first)

    def _keep_original(self, t):
        """只有一段的视频，原片和成片是同一个文件：先另存一份，否则重新拼接会把原片盖掉、换不回去。"""
        if len(t['segs']) == 1 and t.get('local'):
            o = t['segs'][0]['takes'][0]; f = Path(t['local'])
            if o.get('local') == str(f) and f.is_file():
                keep = f.with_name(f.stem + '_seg1.mp4'); part = keep.with_suffix('.part')
                shutil.copyfile(f, part); part.replace(keep)
                o['local'] = t['segs'][0]['local'] = str(keep)

    # ---- 写提示词 ----
    def _photo(self, k):
        """这一单的第 k 张原照片（worker 生成结束时留在 Mac 上的）；没有就返回 None。"""
        f = self.out / f'{self.jid}_photo{k + 1}.jpg' if isinstance(k, int) and not isinstance(k, bool) else None
        return f.read_bytes() if f and f.is_file() else None

    def _anchors(self, t, i, ratio=None, photos=(), redoing=(), tool='kling'):
        """这一段重新生成时的首尾帧（锁住接缝）：返回 (首帧, 末帧或 None, 有没有上一段, 有没有下一段)。
        ratio：照片裁成的画幅（数值），按人头位置裁；redoing：同一批里还没做出来的段，和它们之间的接缝用原照片，不用旧画面。"""
        segs = t['segs']; s = segs[i]; cur = picked(s)['local']
        isk = lambda k: isinstance(k, int) and not isinstance(k, bool)
        def photo(k):
            b = self._photo(k)
            return framed(b, ratio, photos[k] if k < len(photos) else None) if b else None
        prev = picked(segs[i - 1])['local'] if i > 0 else None
        nxt = picked(segs[i + 1])['local'] if i + 1 < len(segs) else None
        cut = i > 0 and isk(s.get('first')) and segs[i - 1].get('last') != s['first']   # 上一段没有落在这张照片上（Muse）：本来就是切过来的，仍从照片开始
        cut_next = bool(nxt) and isk(segs[i + 1].get('first')) and s.get('last') != segs[i + 1]['first']   # 下一段是切过去的新镜头：不用落在它的开头上
        if cut_next and t.get('anime'):
            nxt = None
        first = (photo(s['first']) or (frame_at(cur, 0, 1600) if cut else None) if isk(s.get('first')) and (not prev or cut or i - 1 in redoing) else None) or (last_frame(prev) if prev else frame_at(cur, 0, 1600))
        last = None
        if nxt:
            last = (photo(s['last']) if isk(s.get('last')) and i + 1 in redoing else None) or frame_at(nxt, 0, 1600)
        elif s.get('last') is not None:
            last = photo(s['last']) or last_frame(cur)
        if not locks_end(tool):   # 这个模型不收末帧：别让提示词以为有
            last = None
        return framed(first, ratio), framed(last, ratio), bool(prev) and not (cut and t.get('anime')), bool(nxt)

    def _frame(self, job, t, idx, tool):
        """这次用什么画幅：返回 dict(ratio, note, changed)。
        平时沿用成片的画幅；如果它会切掉人、而且整条都在重做，就换成不切人的（只换几段会和别的段对不上，只能提醒）。"""
        sb = job['params'].setdefault('storyboard', {}) or {}; photos = _hero.photos_of(sb)
        used = sorted({k for s in t['segs'] for k in (s.get('first'), s.get('last')) if isinstance(k, int) and not isinstance(k, bool) and k < len(photos)})
        have = [k for k in used if self._photo(k)]
        todo = [k for k in have if not _framing.known(photos[k])]
        if todo:   # 旧任务看图时还没记人在哪
            try:
                for k, x in zip(todo, self.planner.locate([self._photo(k) for k in todo])):
                    photos[k].update(x)
            except Exception as e:
                self.log('没看清照片里人的位置，照旧居中裁', str(e)[:120])
        raw = picked(t['segs'][0]) or {}   # 用片段原来的画幅：成片可能做过电影化后期（裁成宽银幕），不能拿它定重做的画幅
        info = probe(raw['local']) if raw.get('local') and Path(raw['local']).is_file() else probe(t['local'])
        near = lambda ks: min(ks, key=lambda k: abs(_framing.CANDIDATES[k] - info['w'] / info['h']))
        cur = near(_framing.CANDIDATES); allowed = ['16:9', '9:16'] if tool == 'veo' else None
        mine = [photos[k] for k in used]
        now = near(allowed) if allowed else cur
        label = lambda r: _framing.cuts([photos[k] if k in used else {} for k in range(len(photos))], r)
        bad = label(now)
        if bad:
            best, _ = _framing.choose(mine, allowed); whole = len(idx) == len(t['segs'])
            if best and best != now and not label(best):
                if whole:
                    return dict(ratio=best, changed=True, note=f'画幅从 {cur} 换成 {best}：原来的会切掉{bad}，首尾画面是锁死的，光改文字救不回来')
                return dict(ratio=now, changed=False, note=f'⚠ {now} 会切掉{bad}。换成 {best} 就都在，但要整条一起换：把每一段都选上再重做')
            return dict(ratio=now, changed=False, note=f'⚠ {now} 会切掉{bad}，没有一种画幅能全部留住，建议换一张人站得更紧凑的照片')
        return dict(ratio=now, changed=now != cur, note='')

    def _compile(self, job, t, i, tool, dur, item, anchors, fr):
        """按问题改这一段的提示词，结果写进 item：prompt、triage（每条问题的判断和改动）、missed。
        有旧提示词就只打补丁；没有（很旧的任务、或换到字数更少的模型）才整段重写。"""
        first, last, prev, nxt = anchors; s = t['segs'][i]; segs = t['segs']
        seg = dict(key='redo', i=i, first=0, last=1 if last else None, duration=dur, beat=s.get('beat') or '', has_prev=prev, has_next=nxt)
        imgs = [first] + ([last] if last else [])
        sb0 = job['params'].get('storyboard') or {}; photos = _hero.photos_of(sb0)
        nb = dict(prev=prompt_of(segs[i - 1]) if prev else '', next=prompt_of(segs[i + 1]) if nxt else '')   # 前后两段：接缝要接得上
        extra = self.skills_of(); old = prompt_of(s); note = item.get('note') or ''
        issues = item.get('issues') or [dict(who='user', at=None, desc=note)]
        if len(old) >= 80 and len(old) <= PROMPT_MAX[tool]:
            look = (f'the frame changes to {fr["ratio"]}; the two sent images below are already cropped to it, so judge "image" issues against them. '
                    'If the new frame settles an issue, keep cause "image" and say so in "todo"; still patch framing or camera words that no longer fit, under that issue.') if fr['changed'] else None
            orig = [b for b in (self._photo(k) for k in (s.get('first'), s.get('last'))) if b]
            r = self.planner.revise(job['prompt'], seg, tool, old, issues, imgs, picked(s).get('local'), orig, nb, extra, look)
            item.update(prompt=r['prompt'], triage=r['triage'], missed=r['missed'])
            self.used = [dict(name=skillbook.REVISION, why='先判断每条问题的原因，再只改有问题的句子', chars=len(skillbook.load(skillbook.REVISION)))] + \
                        [dict(name=k, why='你从素材库选的', chars=min(30000, len(x))) for k, x in extra or []]
            return
        ppl = any(p.get('people') for p in photos); chars = skillbook.has_characters(photos)   # 首尾帧是截图，有没有角色沿用看图的结论
        caps = [dict(i=1, caption='首帧：上一段的结尾画面' if prev else '首帧：这一段原来的开头画面', people=ppl, characters=chars),
                dict(i=2, caption='末帧：下一段的开头画面' if nxt else '末帧：这一段原来的结尾画面', people=ppl, characters=chars)]
        sb = dict(sb0, photos=caps[:len(imgs)], seams={'redo': (sb0.get('seams') or {}).get(s.get('key'), '')})
        self.used = self.planner.skills_for(job['prompt'], sb['photos'], len(imgs), extra, prev or nxt, tool=tool)
        prompts, _ = self.planner.compile(job['prompt'], sb, tool, [seg], imgs, 'silent', extra, revise={'redo': dict(prompt=old[:7000], note=note)}, neighbors=nb, lessons=self.hints(tool, job['params'].get('mode')))
        item.update(prompt=prompts['redo'], full=True)

    def _ratio(self, fr):
        return _framing.CANDIDATES[fr['ratio']]

    def _write_prompts(self, job, t, fix, save):
        """只写提示词给用户看，不提交视频。写好的段落重启后不重写。"""
        fix['status'] = 'writing'; save()
        tool = MODES[fix['mode']]['tool']
        try:
            idx = [x['seg'] for x in fix['items']]
            fr = self._frame(job, t, idx, tool); fix.update(ratio=fr['ratio'], ratio_note=fr['note'], ratio_changed=fr['changed'])
            photos = _hero.photos_of(job['params'].get('storyboard'))
            for x in fix['items']:
                if not x.get('prompt'):
                    x['old'] = prompt_of(t['segs'][x['seg']])   # 页面拿它标出改了哪里
                    self._compile(job, t, x['seg'], tool, x['dur'], x, self._anchors(t, x['seg'], self._ratio(fr), photos, idx, tool), fr); fix['skills_used'] = self.used; save()
            fix['status'] = 'ready'
        except Exception as e:
            fix.update(status='failed', error=f'新提示词没写成，没有提交视频：{str(e)[:200]}')
            self.log('按问题重写提示词失败', job['id'], str(e)[:160])
        save()

    # ---- 生成一个新版本 ----
    def _submit(self, job, t, i, s, tk, save):
        cur = picked(s)['local']; tool = tk['tool']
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
                left = [k for k, x in enumerate(t['segs']) if any(y['status'] in BUSY for y in x.get('takes') or [])]   # 同一批里还没做的段
                batch = [x['i'] for x in (t.get('last_redo') or {}).get('parts') or []] or left
                fr = dict(ratio=tk['ratio'], changed=False, note='') if tk.get('ratio') else self._frame(job, t, batch, tool)
                for x in (y for k in batch for y in t['segs'][k].get('takes') or [] if y['status'] in BUSY):
                    x['ratio'] = fr['ratio']      # 一批只定一次画幅，后面的段跟着用
                photos = _hero.photos_of(job['params'].get('storyboard'))
                anchors = self._anchors(t, i, self._ratio(fr), photos, left, tool); first, last = anchors[:2]
                imgs = [first] + ([last] if last else [])
                if tk.get('given'):
                    prompt = tk['given']          # 用户看过、改过的提示词原样用
                else:
                    it = dict(note=tk['note'], issues=tk.get('issues')); self._compile(job, t, i, tool, tk['dur'], it, anchors, fr); prompt = it['prompt']
                    tk['triage'] = it.get('triage')
                    if it.get('triage') and not any(x['edits'] for x in it['triage']) and not fr['changed']:
                        raise NoUse('；'.join(x['todo'] or x['why'] for x in it['triage'])[:200])
                ratio = fr['ratio']
                sub = dict(duration=tk['dur'], resolution=tk['res'] if TOOLS[tool]['res'] else '1080p')
        except NoUse as e:
            tk.update(status='failed', error=f'这几条改提示词没有用，所以没有提交、没有扣视频费：{e}'); return
        except Exception as e:   # 还没提交，不花视频的钱
            tk.update(status='failed', error=f'准备时出错，没有提交、没有扣视频费：{str(e)[:160]}'); self._drop_ref(tk); return
        tk['prompt'] = prompt; tk.pop('given', None)
        task = dict(tool=tool, name=TOOLS[tool]['name'], n=t.get('n', 1), seg=i, ratio=ratio, audio=False, **sub)
        tk['status'] = 'submitting'; save()   # 先写库再提交
        try:
            tid, err, _ = self.submit(self.base, self.token, task, prompt, ratio, imgs)
        except Exception as e:
            tk.update(status='unknown', error=f'提交时网络出错，是否已建任务未知：{type(e).__name__}'); save(); return
        if tid:
            tk.update(status='running', task_id=tid, submitted_at=time.time(), draft=is_draft(task))
        else:
            tk.update(status='failed', error=err); self._drop_ref(tk)
        save()

    def _wait(self, tk, f, save, timeout=SEG_TIMEOUT_S):
        """等一个已提交的任务做完并下载到 f；结果写进 tk（status / usd / local / dur / error）。"""
        errs = 0
        from pipeline import seg_timeout
        timeout = max(timeout, seg_timeout(tk.get('tool')))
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
                if time.time() - tk.get('submitted_at', time.time()) > timeout:
                    tk.update(status='unknown', error=f'超过 {timeout // 60} 分钟仍未完成，请到 Compass 核对'); return
                self.sleep(self.check_s); continue
            tk['usd'] = r.get('usd'); tk.pop('warn', None)
            if r['status'] == 'failed':
                tk.update(status='failed', error=r.get('error') or '生成失败'); self._drop_ref(tk); return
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
            ct = []; stitch([picked(s)['local'] for s in t['segs']], tmp, audio=keeps_sound(t), cuts=cut_seams(t['segs']), times=ct, smooth='trim' if t.get('anime') else True, lossless=True); t['cut_times'] = ct   # 后面一定做后期：中间文件无损
            if t.get('music') == 'ok' or t.get('music_add'):
                self.add_music(job, t, tmp, tmp2)
            from finishing import finish_inplace
            t['cine'] = finish_inplace(tmp, t.get('scope'), self.log, ct, t) or t.get('cine')
            tmp.replace(final)
            url = self.publish(t, final, None)
            if url.startswith('/outputs/'):   # 本机链接不变，浏览器会用旧缓存
                url += f'?v={int(time.time())}'
            info = probe(final)
            t.update(video=url, local=str(final), actual_duration=round(info['dur'], 1) if info['dur'] else None,
                     restitch=False, redo_error=None)
            if t.pop('music_add', None):
                t['music'] = 'ok'; t.pop('music_missed', None)
                t['warn'] = '；'.join(x for x in (t.get('warn') or '').split('；') if not x.startswith('配乐没生成成功')) or None
            for h in t.get('hd') or []:   # 高清版是按换段之前的成片做的
                h['stale'] = True
        except Exception as e:
            if t.pop('music_add', None):   # 只是补配乐：原来的成片还在，可以再点一次
                t['restitch'] = False; t['redo_error'] = f'配乐没补上：{str(e)[:160]}'; self.log('补配乐没做成', jid, str(e)[:200]); return
            t['redo_error'] = f'新版本已生成，但重新拼接出错：{str(e)[:160]}（版本都还在，可以再点一次“用这个版本”）'
            self.log('重新拼接失败', jid, str(e)[:200])
        finally:
            tmp.unlink(missing_ok=True); tmp2.unlink(missing_ok=True)

    def add_music(self, job, t, f, tmp):
        """给 f 配上这一单原来的那首音乐（就地替换）。"""
        found = sorted(self.out.glob(f'{job["id"]}_music.*'))
        found = [x for x in found if x.suffix != '.mp4']
        if found:
            data, ext = found[0].read_bytes(), found[0].suffix[1:]
        else:   # 旧任务没有留配乐：再生成一首
            data, ext = self.planner.music(job['params'].get('music') or DEFAULT_MUSIC, probe(f)['dur'] or 20)
            (self.out / f'{job["id"]}_music.{ext}').write_bytes(data)
        t['music_file'] = True
        t['beat'] = mix_music(f, data, ext, tmp, t.get('cut_times'), voiced=has_voice(t)); tmp.replace(f)

    def _review(self, job, t):
        """换了新片段就是新的一轮：上一轮的结论留个底（第几轮、几个问题），再重新检查。"""
        old = t.get('review') or {}
        if old and not old.get('error'):
            t.setdefault('rounds', []).append(dict(round=t.get('round', 1), verdict=old.get('verdict'), issues=len(old.get('issues') or []), at=time.time()))
        t['round'] = t.get('round', 1) + 1
        try:
            n = len((job['params'].get('storyboard') or {}).get('photos') or []) or (job['params'].get('n_images') or 0 if t.get('anime') else 0)   # 动画的分镜图不在 storyboard.photos 里
            photos = [b for b in map(self._photo, range(n)) if b]
            segs = [dict(s, local=picked(s)['local'], duration=picked(s).get('dur') or s['duration']) for s in t['segs']]
            t['review'] = self.planner.review(t['local'], job['prompt'], job['params'].get('storyboard'), segs, photos, t.get('cut_times'))
            if job['params'].get('mode') != 'anime':
                import _lessons
                self.learn(lambda db: (_lessons.note_review(db, t['tool'], t['review'], job=job['id']),
                                       _lessons.note_redo(db, t['tool'], [(i, picked(s)) for i, s in enumerate(t['segs'])], t['review'], job=job['id'])))
        except Exception as e:
            t['review'] = dict(error=str(e)[:200])
        t.pop('review_due', None)


def share_with(blob):
    return lambda data: blob.put(f'myvideo/ref/{uuid.uuid4().hex}.mp4', data, 'video/mp4', ttl_days=1)

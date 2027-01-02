"""照片里没有的主角（Mac 端）：画定妆图；确认后把它画进每段开头 / 结尾用的照片里。记录格式和「还差什么」见 api/_hero.py。

- 画图和动画分镜同一条路（animator.Anime._image）：Mac 主人自己的任务先用他的 Gemini 账号，不行再走 Compass。
- 画进照片之后 AI 对着定妆图和原照片查一次（头数、样子、原来的人有没有被改掉），有硬伤自动重画一次，再不行就把问题写出来让用户看。
- 画好的图和原照片同一个画幅，之后裁切、首尾帧、复核都把它当原照片用。原照片不动。
"""
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import _framing
import _hero
from _compass import crop_to
from animator import Anime
from maclib import to_jpeg
from planner import PlanError, _shrink, _size, parse_json
import base64

RATIOS = {'1:1': 1, '2:3': 2 / 3, '3:2': 1.5, '3:4': .75, '4:3': 4 / 3, '9:16': 9 / 16, '16:9': 16 / 9}   # 两条画图的路都支持的画幅
PARALLEL = 3


def nearest(w, h):
    return min(RATIOS, key=lambda k: abs(RATIOS[k] - w / h))


def overlay(sb, images):
    """画进了主角的照片换成新的那张；没有主角原样返回。文件不在了就抛错：不能悄悄退回没有主角的照片去花额度。"""
    h = _hero.active(sb)
    if not h or not images:
        return images
    out = list(images)
    for k, f in (h.get('frames') or {}).items():
        v = _hero.cur(f)
        if v and int(k) < len(out):
            if not Path(v['local']).is_file():
                raise ValueError(f'照片 {int(k) + 1} 画好的主角图已经不在 Mac 上了，请重新看分镜')
            out[int(k)] = Path(v['local']).read_bytes()
    return out


class Heroes:
    def __init__(self, planner, image, publish, log=print):
        """image(parts, ratio, owner) -> (图片字节, 花费)；publish(文件) -> 手机能看的链接。"""
        self.planner, self.image, self.publish, self.log = planner, image, publish, log

    def draw(self, job, images, folder, save):
        """做 want 里的那件事，做完（或做不成，写明原因）回到分镜这一步。"""
        sb = job['params']['storyboard']; h = sb['hero']; want = h.get('want') or {}
        try:
            if want.get('op') == 'sheet':
                self._sheet(job, h['list'][want['i']], want, images, folder)
            elif want.get('op') == 'frames':
                self._frames(job, sb, h, want, images, folder, save)
        except PlanError as e:
            h['error'] = f'没画成：{str(e)[:200]}'; self.log('定妆图没画成', job['id'], str(e)[:160])
        h['want'] = None; job.update(status='planned', error=None); save()

    def _keep(self, x, folder, name, data, usd, ratio=None, **more):
        folder.mkdir(parents=True, exist_ok=True); v = x.setdefault('v', [])
        raw = folder / f'{name}.tmp'; raw.write_bytes(data)
        try:
            b = to_jpeg(raw, 1920, 2)
        finally:
            raw.unlink(missing_ok=True)
        f = folder / f'{name}_v{len(v) + 1}.jpg'; f.write_bytes(crop_to(b, ratio) if ratio else b)
        v.append(dict(local=str(f), url=self.publish(f), usd=round(usd, 4), at=time.time(), **{k: y for k, y in more.items() if y}))
        x['pick'] = len(v) - 1

    # ---- 定妆图 ----
    def _sheet(self, job, x, want, images, folder):
        old = _hero.cur(x); note = want.get('note') or ''; sb = job['params']['storyboard']
        parts = [{'text': f'''CHARACTER DESIGN of ONE subject that will be added to the pictures below: {x["look"]} (called "{x["name"]}" in the story).
Story, for context only: {job["prompt"][:600]}
Draw it in exactly the same medium, rendering style, colour palette and light as the style pictures, so that it looks like it was painted by the same hand.
Show the same single subject twice, side by side: on the left at rest in a three-quarter view, on the right in its main movement seen from the side. Both views have identical anatomy, colours, markings and proportions.
Get every number in the description exactly right (how many heads, necks, wings, legs, tails) and make each of them clearly visible and separate in BOTH views, none hidden behind another.
Whole body in frame, plain very light background, no scenery, no people, no text, no labels.'''
                  + (f'\nThe user looked at the previous design (attached first) and asks for this change, keep everything else: {note}' if note and old else f'\nThe user also asks: {note}' if note else '')}]
        if note and old:
            parts += [{'text': 'The previous design:'}, Anime._inline(Path(old['local']).read_bytes())]
        for b in images[:2]:
            parts += [{'text': 'Style picture (copy its style only, not its content):'}, Anime._inline(_shrink(b, 1280))]
        b, usd = self.image(parts, '4:3', job.get('owner'))
        self._keep(x, folder, f'hero_{job["id"]}_s{want["i"] + 1}', b, usd, note=note, look=x['look'])

    # ---- 画进照片 ----
    def places(self, job, sb, only):
        """每张照片里主角该在哪、什么姿势（英文）；这张不该出现就给 None。按用户现在的分镜文字定。"""
        from _core import resolve_plan
        who = '\n'.join(f'- {x["name"]}：{x["look"]}' for x in sb['hero']['list'])
        use = {k: [] for k in only}
        for t in resolve_plan(job['params'])['plan']:
            for n, s in enumerate(t['segs']):
                b = (sb.get('beats') or {}).get(s['key']) or ''
                if s.get('first') in use:
                    use[s['first']].append(f'第 {n + 1} 段从这张开始：{b}')
                if s.get('last') in use and s.get('last') is not None:
                    use[s['last']].append(f'第 {n + 1} 段在这张结束：{b}')
        ph = {p['i'] - 1: p for p in sb.get('photos') or []}
        lines = '\n'.join(f'图片{k + 1}：{ph[k].get("caption", "")}（{ph[k].get("composition", "")}）\n  ' + '\n  '.join(dict.fromkeys(use[k])) for k in only)
        ask = f'''一条视频由几段拼成，每一段都从一张照片开始。下面的主角不在照片里，要先把它画进照片，再交给视频模型：
{who}
用户的想法：{job["prompt"]}
照片，以及用到它的段落：
{lines}

请决定每张照片里主角在哪、什么姿势：
- 段落从这张照片开始、而且这一段里主角会出现：照片里就必须已经有它（视频模型只看得到这张图），姿势是这一段动作刚开始的那一刻，例如要起飞就刚刚展开翅膀、脚快离地；要从左边飞进来就已经在画面左侧飞着。
- 只在这张照片结束的：姿势是动作快做完的那一刻。
- 前后段落里它往哪个方向走，这里就朝哪个方向。大小要和照片里的人、建筑成比例，离镜头不要太近，不挡住人的脸，整个身体都在画面里；角度要让它的特征都看得见（例如两个头要前后错开、都露出来）。
- 用到这张照片的段落里主角都不出现：show 给 false。
只输出 JSON：{{"photos": [{{"i": 图片编号, "show": true, "place": "English, 1-2 sentences: where in the frame, size relative to people or pillars, pose, direction it faces"}}]}}'''
        d = parse_json(self.planner.chat([{'type': 'text', 'text': ask}], max_tokens=1500, step='写分镜·主角站位'))
        got = {int(x['i']) - 1: (str(x.get('place') or '').strip()[:500] if x.get('show') else None) for x in d.get('photos') or [] if isinstance(x, dict) and str(x.get('i')).isdigit()}
        if any(k not in got or got[k] == '' for k in only):
            raise PlanError('AI 没说清主角在每张照片里的位置，请再点一次')
        return got

    def _frames(self, job, sb, h, want, images, folder, save):
        fr = h.setdefault('frames', {}); note = want.get('note') or ''
        only = [k for k in want['only'] if 0 <= k < len(images) and k not in (want.get('done') or [])]
        if not only:
            return
        again = {k for k in only if _hero.cur(fr.get(str(k)))}   # 用户要重画的：沿用原来定的站位
        need = [k for k in only if not (k in again and fr[str(k)].get('place'))]
        places = {k: fr[str(k)]['place'] for k in only if k not in need}
        if need:
            places.update(self.places(job, sb, need))
        todo = []
        for k in only:
            if places[k] is None and not note:
                fr[str(k)] = dict(skip='这一段里它不出现')
            else:
                f = fr[str(k)] = fr[str(k)] if k in again else {}
                f.pop('skip', None); f['place'] = places[k] or 'where the user asks for it'; todo.append(k)
        errs = []
        with ThreadPoolExecutor(PARALLEL) as ex:
            jobs = {ex.submit(self._one, job, sb, k, fr[str(k)], images[k], note, folder): k for k in todo}
            for j in as_completed(jobs):
                k = jobs[j]
                try:
                    j.result(); want.setdefault('done', []).append(k)
                except (PlanError, ValueError, OSError) as e:
                    errs.append(f'照片 {k + 1}：{str(e)[:120]}')
                    if not _hero.cur(fr[str(k)]):
                        fr.pop(str(k))
                save()
        if errs:
            raise PlanError('；'.join(errs))

    def _one(self, job, sb, k, f, photo, note, folder):
        w, hh = _size(photo) or (3, 4); old = _hero.cur(f); bad = []; n0 = len(f.get('v') or [])
        for _ in range(2):
            b, usd = self.image(self._parts(sb, f['place'], photo, old if note else None, note, bad), nearest(w, hh), job.get('owner'))
            self._keep(f, folder, f'hero_{job["id"]}_p{k + 1}', b, usd, w / hh, note=note)
            v = f['v'][-1]; bad, v['box'] = self._check(job, sb, photo, Path(v['local']).read_bytes(), f['place'] + (f'. User asked: {note}' if note else ''))
            if not bad:
                break
            v['problems'] = bad
        # 两次都有问题：先要画出了主角的（检查找得到它的头），再看问题少的，一样就用先画的（2027-01-02 真跑：第二次干脆没画鸟）
        f['pick'] = min(range(n0, len(f['v'])), key=lambda i: (not f['v'][i].get('box'), len(f['v'][i].get('problems') or []), i))

    def _parts(self, sb, place, photo, old, note, bad):
        n = len(sb['hero']['list'])
        parts = [{'text': f'''EDIT the base picture: add {"this subject" if n == 1 else "these subjects"} to it and change nothing else.
{chr(10).join(f'- {x["name"]}: {x["look"]}' for x in sb["hero"]["list"])}
Where and how: {place}
Copy the subject exactly from its design picture: same anatomy, same number of heads, necks, wings and legs, same colours and markings. Each design picture shows the same single subject twice; in the base picture it appears only ONCE, as one body.
Every counted feature must be clearly visible from this angle.
Everything already in the base picture stays as it is: the same people with the same faces, clothes and poses, the same buildings, framing, camera angle, colours and light. The subject is painted in the same medium and lit by the same light, with a matching shadow or reflection. Full picture edge to edge, no border, no text.'''
                  + (f'\nThe user asks for this change compared with the previous version: {note}' if note else '')
                  + ('\nA previous attempt had these mistakes, avoid them: ' + '; '.join(bad) if bad else '')},
                 {'text': 'The base picture:'}, Anime._inline(_shrink(photo, 2048))]
        for x in sb['hero']['list']:
            parts += [{'text': f'Design of {x["name"]} (one subject, drawn twice):'}, Anime._inline(Path(_hero.cur(x)['local']).read_bytes())]
        if old:
            parts += [{'text': 'The previous version:'}, Anime._inline(Path(old['local']).read_bytes())]
        return parts

    def _check(self, job, sb, photo, data, place):
        """返回 ([硬伤], 主角头部的位置)。检查没做成：写一条提醒，不当通过。"""
        img = lambda b, e: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, e)).decode()}}
        c = [{'type': 'text', 'text': f'''核对一张图：在【原图】里加进了主角，得到【新图】。主角：{"；".join(f'{x["name"]}（{x["look"]}）' for x in sb["hero"]["list"])}。
要求的位置和姿势：{place}
【定妆图】里同一个主角画了两遍，是两个角度，实际只有一个。
只报明显的硬伤：主角没画出来、画了不止一个；头、脖子、翅膀、腿的数量和定妆图不一样，或者该看见的头被挡住；颜色、样子明显不是同一个；画风明显和原图不一样；原图里的人少了、多了、换了脸或换了衣服；场景或构图明显变了；有文字、边框、拼图。位置和要求稍有出入不算。'''}]
        for x in sb['hero']['list']:
            c += [{'type': 'text', 'text': f'【{x["name"]} 定妆图】'}, img(Path(_hero.cur(x)['local']).read_bytes(), 768)]
        c += [{'type': 'text', 'text': '【原图】'}, img(photo, 1024), {'type': 'text', 'text': '【新图】'}, img(data, 1280),
              {'type': 'text', 'text': '只输出 JSON：{"problems": ["一句话写清哪里不对"], "heads": [left, top, right, bottom]}。没有硬伤 problems 就给空数组，最多 3 条。heads 是新图里主角头部（有几个头就全包进去）的范围，坐标是 0–1000 的整数。'}]
        try:
            d = parse_json(self.planner.chat(c, max_tokens=1500, step='看图·主角检查'))
            return [str(x).strip()[:160] for x in d.get('problems') or [] if str(x).strip()][:3], _framing.box(d.get('heads'))
        except Exception as e:
            self.log('主角图检查没做成', job['id'], str(e)[:120]); return ['AI 没检查成这张，请自己看一眼'], None

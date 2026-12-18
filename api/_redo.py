"""单段重做 + 多版本挑选（专业工具的做法：只换坏的那一段，旧版本留着，随时换回去）。
Vercel 和本机共用：这里只报价、改任务记录、排队（status=redo_queued）；真正生成、拼接由 Mac 的 segredo.py 做。

每段的版本存在 seg['takes']：版本 1 是原片，之后每次重做加一个；seg['pick'] 是成片里用的那个。
"""
import json, time
from _core import TOOLS, per_second_usd, review_usd, MUSIC_USD

REDO_PROMPT_USD = 0.10   # Opus 5.5 只写一段的导演提示词
MAX_TAKES = 6
BUSY = ('queued', 'submitting', 'running')
MODES = {   # 2026-12-18 调研结论：有家人用可灵；没有真人用 Veo / Seedance；只改几秒只有 Seedance 能做
    'kling': dict(name='可灵 V4', tool='kling', edit=False, tip='有家人出镜时用：人物最稳定'),
    'veo': dict(name='Veo 3.1', tool='veo', edit=False, tip='风景、空镜、插画；每段只能 4 / 6 / 8 秒'),
    'seedance': dict(name='Seedance 2.5', tool='seedance', edit=False, tip='没有真人的画面；有清晰真人脸会被拒（不扣费）'),
    'seedance_edit': dict(name='Seedance 2.5 只改几秒（试验）', tool='seedance', edit=True,
                          tip='只改这一段里指定的几秒，其余画面保留；没有真人才能用；原片秒数也计费'),
}


def picked(s):
    ts = s.get('takes') or []
    k = s.get('pick', 0)
    return ts[k] if isinstance(k, int) and 0 <= k < len(ts) else None


def seg_len(s):
    return float((picked(s) or {}).get('dur') or s['duration'])


def take_dur(tool, want):
    lo, hi = TOOLS[tool]['dur']
    if tool == 'veo':
        return min((4, 6, 8), key=lambda x: (abs(x - want), -x))
    return max(lo, min(hi, int(round(want))))


def ensure_takes(t):
    """第一次重做前，把原片登记成版本 1。"""
    for s in t.get('segs') or []:
        if not s.get('takes'):
            s['takes'] = [dict(k=0, label='原片', tool=t['tool'], status='done', local=s.get('local'), usd=s.get('usd_actual'))]
            s['pick'] = 0


def _find(job, n, seg):
    try:
        n, i = int(n), int(seg)
        if n < 0 or i < 0:
            raise IndexError
        t = job['tasks'][n]; s = t['segs'][i]
    except (IndexError, KeyError, TypeError, ValueError):
        raise LookupError('找不到这一段')
    if t.get('status') != 'done':
        raise ValueError('这条视频还没生成好，不能重做其中一段')
    return t, i, s


def quote(job, req, max_usd):
    """报价，不写任何东西。"""
    t, i, s = _find(job, req.get('n'), req.get('seg'))
    m = MODES.get(req.get('mode'))
    if not m:
        raise ValueError('不支持的做法')
    tool = m['tool']
    res = t['resolution'] if t.get('resolution') in ('720p', '1080p', '4k') else '1080p'
    want = seg_len(s); notes = []
    if m['edit']:
        dur = want
        if not 4 <= dur <= 30:
            raise ValueError('这一段不到 4 秒，Seedance 不能只改其中几秒，请用重新生成')
        try:
            a, b = float(req.get('start')), float(req.get('end'))
        except (TypeError, ValueError):
            raise ValueError('写清楚要改这一段的第几秒到第几秒')
        if not (0 <= a < b <= dur + 0.05):
            raise ValueError(f'要改的时间要在这一段的 0–{dur:.1f} 秒之内')
        video = per_second_usd('seedance', res, False) * dur * 2
        notes.append('原片的秒数也计费，所以比重新生成贵')
        extra = dict(start=round(a, 1), end=round(b, 1))
    else:
        dur = take_dur(tool, want)
        if abs(dur - want) > 0.6:
            notes.append(f'这一段原来 {want:.0f} 秒，{TOOLS[tool]["name"]} 做 {dur} 秒，成片总长会跟着变')
        video = per_second_usd(tool, res, False) * dur
        extra = {}
    if tool == 'veo' and t['tool'] != 'veo':
        notes.append('Veo 只有横竖两种比例，和原片比例不同时会补边')
    total = sum(seg_len(x) for x in t['segs']) - want + dur
    music = MUSIC_USD if t.get('music') == 'ok' and not t.get('music_file') else 0
    usd = round(video + (0 if m['edit'] else REDO_PROMPT_USD) + review_usd(total) + music, 2)
    if usd > max_usd:
        raise ValueError(f'预估 ${usd} 超过单次上限 ${max_usd}')
    return dict(mode=req['mode'], tool=tool, name=m['name'], tip=m['tip'], dur=dur, res=res, usd=usd, video_usd=round(video, 2),
                review_usd=review_usd(total), notes=notes, **extra)


def request(db, jid, req, max_usd, read_job):
    """op=quote 报价；op=redo 加一个新版本并排队（会扣费）；op=pick 换用某个版本（免费，Mac 重新拼接）。"""
    job = read_job(db, jid)
    if not job:
        raise LookupError('找不到这个任务')
    op = req.get('op')
    if op == 'quote':
        return quote(job, req, max_usd)
    if job['status'] in ('redo_queued', 'redoing'):
        raise PermissionError('上一个修改还在处理，等它做完再改')
    if job['status'] != 'done':
        raise ValueError('视频还没生成好')
    t, i, s = _find(job, req.get('n'), req.get('seg'))
    ensure_takes(t)
    if op == 'pick':
        try:
            k = int(req.get('take'))
            tk = s['takes'][k]
        except (IndexError, TypeError, ValueError):
            raise LookupError('找不到这个版本')
        if tk['status'] != 'done':
            raise ValueError('这个版本没有生成成功，不能用')
        if k == s.get('pick', 0):
            return job
        s['pick'] = k; t['restitch'] = True
    elif op == 'redo':
        q = quote(job, req, max_usd)
        if any(x['status'] in BUSY for x in s['takes']):
            raise PermissionError('这一段已经在重做了')
        if len(s['takes']) >= MAX_TAKES:
            raise ValueError(f'这一段最多 {MAX_TAKES} 个版本，先删掉不要的再试')
        note = str(req.get('note') or '').strip()[:400]
        if not note:
            raise ValueError('写一句这段哪里不好、想怎么改')
        s['takes'].append(dict(k=len(s['takes']), label=q['name'], mode=q['mode'], tool=q['tool'], dur=q['dur'], res=q['res'],
                               status='queued', note=note, usd_est=q['usd'], created=time.time(),
                               **{x: q[x] for x in ('start', 'end') if x in q}))
    else:
        raise ValueError('不支持的操作')
    _, n = db.q("UPDATE MyVideoJob SET status='redo_queued', tasks=?, updated=? WHERE id=? AND status='done'",
                [json.dumps(job['tasks'], ensure_ascii=False), time.time(), jid])
    if n != 1:
        raise PermissionError('任务刚刚有变化，请刷新后再试')
    return read_job(db, jid)

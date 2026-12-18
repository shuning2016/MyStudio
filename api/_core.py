"""MyAIS Studio 公共逻辑：工具能力、单价、参数映射与预估。
本机服务器（server.py）和 Vercel 在线预览（api/*.py）共用这一份，保证预估一致。
不含任何密钥。
"""

import re

# 支持的视频工具（2026-12-17 选定：Seedance / 可灵 / Veo，各用最好的型号）
TOOLS = {
    'seedance': dict(name='Seedance 2.5', model='dreamina-seedance-2-5-260628',
                     res=['720p', '1080p', '4k'], dur=(4, 30), ratios='all',
                     note='每段用首尾帧；3 张以上照片按顺序两两接力'),
    'kling': dict(name='可灵 V4', model='kling-v4-tokenhub',
                  res=None, dur=(3, 15), ratios='crop',
                  note='每段用首尾帧，照片按顺序两两接力；分辨率由模型决定（实测 1660×1244）'),
    'veo': dict(name='Veo 3.1', model='veo-3.1-generate-001',
                res=['720p', '1080p', '4k'], dur=(4, 8), ratios=['16:9', '9:16'],
                note='每段最长 8 秒，只有 16:9 / 9:16；更长的时长分段接力后拼接'),
}
RATIO_VAL = {'adaptive': None, '9:16': 9 / 16, '3:4': 3 / 4, '1:1': 1, '4:3': 4 / 3, '16:9': 16 / 9, '21:9': 21 / 9}
MAX_JOB_USD_DEFAULT = 30.0
MAX_TOTAL_S = 60   # 单条视频的总时长上限（分段接力后拼接）

_CN = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
_DUR_RE = re.compile(r'([0-9]{1,3}|[零一二两三四五六七八九十]{1,4})\s*(?:秒钟|秒|s\b|sec\b|seconds?\b)', re.I)


def _cn_num(t):
    if t.isdigit():
        return int(t)
    if '十' in t:
        a, _, b = t.partition('十')
        return (_CN.get(a, 1) if a else 1) * 10 + (_CN.get(b, 0) if b else 0)
    return _CN.get(t) if len(t) == 1 else None


def prompt_duration(prompt):
    """提示词里写的总时长（如「二十秒」「20s」），没写返回 None。"""
    for m in _DUR_RE.finditer(prompt or ''):
        n = _cn_num(m.group(1))
        if n and 3 <= n <= 120:
            return n
    return None


def strip_duration_words(prompt):
    """去掉提示词里的时长说法：时长由系统按段控制，否则可灵会照提示词自己拉长（实测要 10 秒给了 20 秒、扣双倍）。"""
    out = _DUR_RE.sub('', prompt or '')
    return re.sub(r'(的)?视频', '视频', out).strip(' ，,。')


def seg_durations(tool, total, k):
    """把总时长分成 k 段，每段都落在该工具支持的取值里，总和尽量等于 total。"""
    lo, hi = TOOLS[tool]['dur']
    if tool == 'veo':
        out = []
        for i in range(k):
            target = (total - sum(out)) / (k - i)
            out.append(min((4, 6, 8), key=lambda x: (abs(x - target), -x)))
        return out
    q, r = divmod(total, k)
    return [max(lo, min(hi, q + (1 if i < r else 0))) for i in range(k)]


def segments(tool, n_img, total):
    """关键帧接力：照片按顺序两两作首尾帧（图1→图2、图2→图3……），保证每张照片都出现在画面里；
    单段放不下的时长，再从上一段的最后一帧接着往下生成。返回每段的 {i, first, last, duration}。
    first/last 是照片下标（从 0 起），first='prev' 表示用上一段视频的最后一帧。"""
    hi = TOOLS[tool]['dur'][1]
    if n_img >= 2:
        pairs = [(i, i + 1) for i in range(n_img - 1)]
    elif n_img == 1:
        pairs = [(0, None)]
    else:
        pairs = [(None, None)]
    k = max(len(pairs), -(-total // hi))
    durs = sorted(seg_durations(tool, total, k), reverse=True)   # 照片之间的段落优先拿长的
    pairs += [('prev', None)] * (k - len(pairs))
    return [dict(i=i, first=a, last=b, duration=d) for i, ((a, b), d) in enumerate(zip(pairs, durs))]


def seg_label(s):
    f = '接着上一段' if s['first'] == 'prev' else (f'图{s["first"] + 1}' if s['first'] is not None else '文字')
    return f + (f'→图{s["last"] + 1}' if s['last'] is not None else '') + f' {s["duration"]}s'


def per_second_usd(tool, res, audio=True):
    """按 2026-12-17/18 实际账单反推的单价（美元/秒），与各厂商 API 公开价基本一致。"""
    if tool == 'seedance':   # token = 宽×高×24×秒/1024，约 $11.7 / 百万 token
        mp = {'720p': 0.93, '1080p': 2.08, '4k': 8.29}[res]
        return mp * 1e6 * 24 / 1024 * 11.7e-6
    if tool == 'kling':
        return 0.19
    if tool == 'veo':
        if audio:
            return 0.60 if res == '4k' else 0.40   # 4k、1080p 实测
        return 0.40 if res == '4k' else 0.20       # 无声按公开价（约一半）
    raise ValueError(tool)


def plan(req):
    """把统一设置映射成每个工具的实际参数，附调整说明和预估费用。"""
    n_img = len(req.get('images') or []) or int(req.get('image_count', 0) or 0)
    count = max(1, min(4, int(req.get('count', 1))))
    audio = req.get('audio', True) not in (False, 0, '0', 'false', 'off')
    out = []
    for t in req.get('tools') or []:
        if t not in TOOLS:
            raise ValueError('不支持的工具')
        cap = TOOLS[t]; notes = []
        res = req['resolution']
        if res not in ('720p', '1080p', '4k'):
            raise ValueError('清晰度只能是 720p / 1080p / 4k')
        if cap['res'] is None:
            res_eff = '模型默认'; notes.append('分辨率由可灵决定')
        else:
            res_eff = res
        want = max(3, min(MAX_TOTAL_S, int(req['duration'])))
        lo, hi = cap['dur']
        segs = segments(t, n_img, want)
        dur = sum(x['duration'] for x in segs)
        if len(segs) > 1:
            notes.append(f'分 {len(segs)} 段接力再拼成一条：' + ' · '.join(seg_label(x) for x in segs))
        if dur != want:
            why = f'每段 {lo}–{hi}s' if t != 'veo' else '每段只能 4/6/8s'
            notes.append(f'总时长 {want}s → {dur}s（{why}）')
        ratio = req['ratio']
        if ratio not in RATIO_VAL:
            raise ValueError('不支持的比例')
        if cap['ratios'] == ['16:9', '9:16']:
            if ratio == 'adaptive':
                ratio_eff = 'auto'
            else:
                ratio_eff = '9:16' if RATIO_VAL[ratio] < 1 else '16:9'
                if ratio_eff != ratio:
                    notes.append(f'比例 {ratio} → {ratio_eff}（Veo 只支持横竖两种）')
        else:
            ratio_eff = ratio
        if n_img == 0 and t == 'kling':
            notes.append('可灵需要至少 1 张照片')
        if n_img and t == 'seedance':
            notes.append('Seedance 会拒绝有清晰真人的照片（不扣费），有人物的照片建议用可灵/Veo')
        usd = round(per_second_usd(t, res if t != 'kling' else '1080p', audio) * dur, 2)
        out.append(dict(tool=t, name=cap['name'], resolution=res_eff, duration=dur, ratio=ratio_eff, audio=audio,
                        segs=segs, notes=notes, usd_each=usd, count=count, usd=round(usd * count, 2)))
    return out


def make_tasks(p):
    """把预估结果展开成任务列表（每个工具 × 每条），每条带自己的分段。"""
    import copy
    return [dict(tool=x['tool'], name=x['name'], n=n, resolution=x['resolution'], duration=x['duration'], ratio=x['ratio'],
                 audio=x['audio'], notes=x['notes'], usd_est=x['usd_each'], status='queued',
                 segs=[dict(s, status='queued') for s in copy.deepcopy(x['segs'])])
            for x in p for n in range(1, x['count'] + 1)]


def estimate(req, max_usd=MAX_JOB_USD_DEFAULT):
    p = plan(req)
    return {'plan': p, 'total': round(sum(x['usd'] for x in p), 2), 'max': max_usd}

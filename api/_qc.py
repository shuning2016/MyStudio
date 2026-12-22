"""成片质检的结论（2026-12-22）：复核有严重问题的成片不算「完成」。Vercel 和 Mac 共用，只做判断，不调用任何接口。

一条成片（任务）的 qc：
- ok：复核没有严重问题（或用户已定稿，接受现状）
- needs_fix：复核有严重问题，页面显示「AI 检查发现问题，待处理」
- unreviewed：复核没做成 / 没复核，页面标「未复核」，但不拦着
整单状态：有一条 needs_fix → needs_fix；否则有出片的 → done；都没出片 → failed。
needs_fix 不是进行中（不进任何 BUSY），是等用户处理：能看、能下载、能重做、能删。
结论只按保留下来的问题推，不信模型自己给的 verdict。
"""
NEEDS_FIX = 'needs_fix'
FINISHED = ('done', NEEDS_FIX)      # 整单已经出片（能重做、能定稿、能删）
FREE_TOOLS = ('museapp',)           # 用自己 Muse 账号的额度，不花钱：可以自动重做
AUTO_ROUNDS = 2                     # 免费工具最多自动重做几轮


def free(tool):
    return tool in FREE_TOOLS


def high(issues):
    return [x for x in issues or [] if x.get('severity') == 'high']


def verdict_of(issues):
    """有严重问题 → redo；只有轻微 → minor；没有 → good。"""
    return 'redo' if high(issues) else 'minor' if issues else 'good'


def gate(t):
    """一条成片的质检结论；还没出片返回 None。"""
    if t.get('status') != 'done':
        return None
    if t.get('final'):
        return 'ok'
    r = t.get('review')
    if not r or r.get('error'):
        return 'unreviewed'
    return NEEDS_FIX if high(r.get('issues')) else 'ok'


def note(t):
    """待处理时给页面的一句话：还剩哪些严重问题。"""
    left = high((t.get('review') or {}).get('issues'))
    return '；'.join(f'第 {x.get("seg")} 段：{x.get("desc")}' for x in left)[:400]


def mark(t):
    """把结论写到任务上（页面直接读 t.qc / t.qc_note）。"""
    g = gate(t)
    if g is None:
        t.pop('qc', None); t.pop('qc_note', None)
        return None
    t['qc'] = g
    if g == NEEDS_FIX:
        t['qc_note'] = note(t)
    else:
        t.pop('qc_note', None)
    return g


def job_status(tasks):
    """整单状态（全部任务都已结束时用）。"""
    gs = [mark(t) for t in tasks]
    if NEEDS_FIX in gs:
        return NEEDS_FIX
    return 'done' if any(g for g in gs) else 'failed'


def auto_request(t, n):
    """免费工具、还有严重问题、轮数没用完：返回一份「按问题重做」的请求（和页面上点按钮发的一样）；否则 None。"""
    if not free(t.get('tool')) or gate(t) != NEEDS_FIX or t.get('restitch'):
        return None
    if (t.get('auto_fix') or {}).get('round', 0) >= AUTO_ROUNDS or (t.get('auto_fix') or {}).get('stop'):
        return None
    iss = (t.get('review') or {}).get('issues') or []
    picks = [k for k, x in enumerate(iss) if x.get('severity') == 'high']
    segs = sorted({int(iss[k]['seg']) - 1 for k in picks})
    if not picks or any(not 0 <= i < len(t.get('segs') or []) for i in segs):
        return None
    return dict(op='redo', n=n, segs=segs, mode=t['tool'], issues=picks)

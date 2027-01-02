"""MyAIS Studio 公共逻辑：工具能力、单价、参数映射与预估。
本机服务器（server.py）和 Vercel 在线预览（api/*.py）共用这一份，保证预估一致。
不含任何密钥。
"""

import re, time

import _framing
import _hero

# 支持的视频工具，各用最好的型号。last=False：接口不收尾帧，只能锁住开头（2026-12-19 加入 Muse）
TOOLS = {
    'seedance': dict(name='Seedance 2.5', model='dreamina-seedance-2-5-260628',
                     res=['480p', '720p', '1080p', '4k'], dur=(4, 30), ratios='all',
                     note='每段用首尾帧；3 张以上照片按顺序两两接力'),
    'kling': dict(name='可灵 V4', model='kling-v4-tokenhub',
                  res=None, dur=(3, 15), ratios='crop',
                  note='每段用首尾帧，照片按顺序两两接力；分辨率由模型决定（实测 1660×1244）'),
    'veo': dict(name='Veo 3.1', model='veo-3.1-generate-001',
                res=['720p', '1080p', '4k'], dur=(4, 8), ratios=['16:9', '9:16'],
                note='每段最长 8 秒，只有 16:9 / 9:16；更长的时长分段接力后拼接'),
    'muse': dict(name='Muse Video 2', model='meta/muse-video-2/image-to-video', text_model='meta/muse-video-2/text-to-video',
                 res=['720p'], dur=(4, 30), ratios='all', last=False, ambient=True,
                 note='只有 720p；只能锁住每段开头，同一处连拍的照片合成一个连续镜头，换地方才切换'),
    # Shuning 自己的 Muse 账号（2026-12-21）：不经过 Compass，Muse 定时来取任务、用账号的每周额度生成（见 _museapp.py）
    'museapp': dict(name='Muse 我的账号', model=None, res=['720p'], dur=(4, 30), ratios='all', last=False, ambient=True, account=True,
                    note='用自己 Muse 账号的每周额度生成，不花 Compass 的钱；要等 Muse 定时来取（约 15 分钟一次），比别的慢'),
}
MUSE_LIKE = ('muse', 'museapp')   # 同一个模型（Muse Video 2）：提示词写法、画幅、720p 都一样
MUSE_FULL_PRICE_AT = 1798732800   # 五折到 2027-01-01（新加坡时间 0 点起按原价报）（fal 页面），之后恢复原价
RATIO_VAL = {'adaptive': None, '9:16': 9 / 16, '3:4': 3 / 4, '1:1': 1, '4:3': 4 / 3, '16:9': 16 / 9, '21:9': 21 / 9}
RESOLUTIONS = ('480p', '720p', '1080p', '4k')   # 480p = 试片：只有 Seedance 有这一档（草稿模式，之后能用同一草稿出高清）
MAX_JOB_USD_DEFAULT = 30.0
MAX_TOTAL_S = 60   # 单条视频的总时长上限（分段接力后拼接）
MUSIC_USD = 0.06   # Lyria 2 一段 30 秒（Vertex 标价 $0.06/30 秒），视频更长就循环
PLAN_USD = 0.08    # 看图 Sonnet 5.5 + 写分镜 Fable 5.2；2026-12-18 实测 1 张图 $0.008 + $0.042，多图留余量
DIRECT_USD = 0.33  # 每个工具：导演提示词 Opus 5.5（首次写缓存）+ 修正轮（读缓存）；2026-12-18 四单真实账单 $0.27–0.34
FILL_USD = 0.06    # 看完图后改了时长 / 工具、多出来的段由 Fable 补写分镜（只用文字，不重新看图）


def review_usd(seconds):
    """成片复核（Opus 5.5 看抽帧）：每秒 4 帧（最多 90 帧）+ 接缝帧 + 原照片。6.5 秒以内看大图，每帧约 $0.0042；更长的看小图，约 $0.0024。"""
    return round(0.08 + min(90, 4 * seconds) * (0.0042 if seconds <= 6.5 else 0.0024), 2)


SOUNDS = ('music', 'silent', 'native')   # 配乐（默认）/ 无声 / 各模型原生声音（分段时接缝会跳，只留兼容）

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


def locks_end(tool):
    return TOOLS[tool].get('last', True)


def shots(n_img, scenes=None):
    """把照片按「同一处、同一个场面」分组（看图时给的 scene 编号，相邻且相同才算一组）。返回 [(第一张, 最后一张)]。没有编号就一张一组。"""
    out = []
    for i in range(n_img):
        sc = (scenes or [None] * n_img)[i] if i < len(scenes or []) else None
        if out and sc is not None and sc == out[-1][2]:
            out[-1][1] = i
        else:
            out.append([i, i, sc])
    return [(a, b) for a, b, _ in out]


def segments(tool, n_img, total, scenes=None):
    """关键帧接力：照片按顺序两两作首尾帧（图1→图2、图2→图3……），保证每张照片都出现在画面里；
    单段放不下的时长，再从上一段的最后一帧接着往下生成。返回每段的 {i, first, last, duration}。
    first/last 是照片下标（从 0 起），first='prev' 表示用上一段视频的最后一帧。"""
    hi = TOOLS[tool]['dur'][1]
    if n_img >= 2 and not locks_end(tool):
        # 锁不住结尾的模型（Muse）：同一处连拍的照片合成一个连续镜头（一段从头拍到尾，不切）；换了地方才切。
        # 2026-12-19 富士山渔港：6 张连拍各开一段，每刀都是构图几乎一样的硬切（跳切），船还往回跳。
        lo, _ = TOOLS[tool]['dur']; out = []; groups = shots(n_img, scenes)
        raw = [total * (b - a + 1) / n_img for a, b in groups]; ds = [int(x) for x in raw]   # 按张数分时长，余数给小数部分大的，总和正好等于 total
        for k in sorted(range(len(raw)), key=lambda k: ds[k] - raw[k])[:total - sum(ds)]:
            ds[k] += 1
        for (a, b), d in zip(groups, ds):
            d = max(lo, d)
            while d > 0:
                piece = min(hi, d) if d - min(hi, d) == 0 or d - min(hi, d) >= lo else d - lo
                first = a if not out or out[-1].get('shot') != a else 'prev'
                out.append(dict(i=len(out), first=first, last=None, duration=piece, shot=a, **({'upto': b} if b > a and first == a else {})))
                d -= piece
        return [{k: v for k, v in s.items() if k != 'shot'} for s in out]
    elif n_img >= 2:
        pairs = [(i, i + 1) for i in range(n_img - 1)]
    elif n_img == 1:
        pairs = [(0, None)]
    else:
        pairs = [(None, None)]
    k = max(len(pairs), -(-total // hi))
    durs = sorted(seg_durations(tool, total, k), reverse=True)   # 照片之间的段落优先拿长的
    pairs += [('prev', None)] * (k - len(pairs))
    return [dict(i=i, first=a, last=b, duration=d) for i, ((a, b), d) in enumerate(zip(pairs, durs))]


def sound_of(req):
    """声音模式：新页面传 sound；老接口只传 audio（True=原生声音）。"""
    snd = req.get('sound')
    if snd in SOUNDS:
        return snd
    if 'audio' in req:
        return 'native' if req['audio'] not in (False, 0, '0', 'false', 'off') else 'silent'
    return 'music'


DEFAULT_RES = '480p'   # Shuning 2026-12-18 定：默认先出 480p 试片，满意了再变清晰


def recommend_tool(photos, res=DEFAULT_RES):
    """按画面内容选工具（专业版结论：按镜头类型路由）。photos 是看图结果 [{people, ...}]。
    480p 试片时，没有真人就用 Seedance：只有它的 480p 真便宜，之后还能用同一份草稿正式出高清。"""
    if photos and any(p.get('people') for p in photos):
        return 'kling', '照片里有真人：可灵人物最稳定，也不会像 Seedance 那样拒收真人照片'
    if res == '480p':
        return 'seedance', ('没有真人' if photos else '没有照片') + '，先出 480p 试片：Seedance 的 480p 约是 1080p 的五分之一价，满意后能用同一份草稿出高清'
    if not photos:
        return 'veo', '没有照片：Veo 文生视频最有电影感'
    return 'veo', '都是风景 / 空镜：Veo 画面最有电影感'


def seg_keys(segs):
    """分镜文字按“哪两张照片之间”对应，不同工具的分段数不同也能对上：照片段 'a-b'，续接段 'tail1'、'tail2'…"""
    keys, k = [], 0
    for s in segs:
        if s['first'] == 'prev':
            k += 1; keys.append(f'tail{k}')
        elif s.get('upto') is not None:
            keys.append(f'{s["first"]}to{s["upto"]}')
        else:
            keys.append(f'{s["first"]}-{s["last"]}')
    return keys


def attach_beats(segs, beats):
    """把分镜文字挂到各段上；续接段数比分镜多时沿用最后一条续接文字，再没有就用最后一段的文字。"""
    if not beats:
        return segs
    last_tail = None; last = None
    for s, key in zip(segs, seg_keys(segs)):
        text = beats.get(key)
        if key.startswith('tail'):
            text = text or last_tail or last
            last_tail = text or last_tail
        if text:
            s['beat'] = text; last = text
    return segs


def seg_label(s):
    f = '接着上一段' if s['first'] == 'prev' else (f'图{s["first"] + 1}' if s['first'] is not None else '文字')
    if s.get('upto') is not None:
        f += f'…图{s["upto"] + 1} 一个镜头'
    return f + (f'→图{s["last"] + 1}' if s['last'] is not None else '') + f' {s["duration"]}s'


def per_second_usd(tool, res, audio=True):
    """按 2026-12-17/18 实际账单反推的单价（美元/秒），与各厂商 API 公开价基本一致。"""
    if tool == 'seedance':   # token = 宽×高×24×秒/1024；每百万 token 的价各档不同。480p / 720p / 1080p 已按实际账单核对，4K 按官方标价
        mp, per_m = {'480p': (0.415, 10.7), '720p': (0.93, 10.7), '1080p': (2.095, 11.7), '4k': (8.29, 4.7)}[res]
        return mp * 24 / 1024 * per_m
    if tool == 'kling':
        return 0.19
    if tool == 'veo':
        if audio:
            return 0.60 if res == '4k' else 0.40   # 4k、1080p 实测
        return 0.40 if res == '4k' else 0.20       # 无声按公开价（约一半）
    if tool == 'museapp':    # 用 Muse 账号的每周额度，不花钱
        return 0.0
    if tool == 'muse':       # 2026-12-17 实际账单 10 秒 $0.40（五折）；声音不另收费
        return 0.04 if time.time() < MUSE_FULL_PRICE_AT else 0.08
    raise ValueError(tool)


ENHANCE_USD_MIN = {'std': 0.4132, 'pro': 4.1322}   # BytePlus 画质增强到 1080p，每分钟成片（≤30fps）；2026-12-18 经 Compass 实测一致


def plan(req):
    """把统一设置映射成每个工具的实际参数，附调整说明和预估费用。"""
    n_img = len(req.get('images') or []) or int(req.get('image_count', 0) or 0)
    count = max(1, min(4, int(req.get('count', 1))))
    sound = sound_of(req)
    audio = sound == 'native'   # 配乐 / 无声 都是无声生成，配乐最后统一加
    out = []
    for t in req.get('tools') or []:
        if t not in TOOLS:
            raise ValueError('不支持的工具')
        cap = TOOLS[t]; notes = []
        res = req['resolution']
        if res not in RESOLUTIONS:
            raise ValueError('清晰度只能是 480p / 720p / 1080p / 4k')
        if cap['res'] is None:
            res_eff = '模型默认'; notes.append('分辨率由可灵决定' + ('，480p 试片不会更便宜' if res == '480p' else ''))
        elif t in MUSE_LIKE:
            res_eff = '720p'
            if res != '720p':
                notes.append('Muse 只有 720p' + ('，比 480p 试片还便宜' if res == '480p' else '，想更清晰可以出片后再放大'))
        elif res not in cap['res']:
            res_eff = cap['res'][0]; notes.append(f'{cap["name"]} 最低 {res_eff}（和 1080p 同价），480p 试片省钱只有 Seedance 能做到')
        else:
            res_eff = res
        want = max(3, min(MAX_TOTAL_S, int(req['duration'])))
        lo, hi = cap['dur']
        photos = req.get('photos') or []
        segs = segments(t, n_img, want, [p.get('scene') for p in photos] if len(photos) == n_img else None)
        for s, k in zip(segs, seg_keys(segs)):
            s['key'] = k
        dur = sum(x['duration'] for x in segs)
        if len(segs) > 1:
            notes.append(f'分 {len(segs)} 段接力再拼成一条：' + ' · '.join(seg_label(x) for x in segs))
        if not locks_end(t) and n_img > 1:
            notes.append('Muse 不能指定结尾画面：同一处连拍的照片合成一个连续镜头，不同地方之间才直接切换')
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
        fixed = None
        same = len(segs) == 1 and len({round(x['w'] / x['h'], 2) for x in photos if x.get('w') and x.get('h')}) == 1   # 一段、照片画幅都一样：不用裁
        if ratio == 'adaptive' and n_img and (t in ('veo',) + MUSE_LIKE or (n_img > 1 and not same)):   # 首尾帧要裁成同一种画幅：选一种不切掉人的
            fixed, why = _framing.choose(photos, cap['ratios'] if t == 'veo' else None)
            if fixed:
                ratio_eff = fixed
            if why:
                notes.append(why)
        if t in MUSE_LIKE and not n_img and ratio == 'adaptive':
            ratio_eff = '16:9'
        cut = _framing.cuts(photos, ratio_eff)
        if cut:
            better = None if ratio == 'adaptive' else _framing.choose(photos, cap['ratios'] if t == 'veo' else None)[0]
            notes.append(f'⚠ {ratio_eff} 会切掉{cut}' + (f'，建议改用 {better} 或自适应' if better and not _framing.cuts(photos, better) else
                                                     '，没有一种比例能全部留住，建议换一张人站得更紧凑的照片'))
        if n_img == 0 and t == 'kling':
            notes.append('可灵需要至少 1 张照片')
        if t == 'museapp':
            notes.append(f'不花 Compass 的钱，但要用你 Muse 账号的每周额度：这次生成 {len(segs) * count} 段、共 {dur * count} 秒；Muse 定时来取任务，要等一会儿')
            if len(segs) > 1:
                notes.append('先拍最难的一段，AI 看过没有大问题才拍其余的；有问题就停下来问你，不会自己重拍')
        if n_img and t == 'seedance':
            notes.append('Seedance 会拒绝有清晰真人的照片（不扣费），有人物的照片建议用可灵/Veo')
        usd = round(per_second_usd(t, res_eff if cap['res'] else '1080p', audio) * dur, 2)
        out.append(dict(tool=t, name=cap['name'], scope=ratio == 'adaptive', resolution=res_eff, duration=dur, ratio=ratio_eff, ratio_req=fixed, audio=audio, sound=sound, own_music=bool(req.get('music_asset')),
                        segs=segs, notes=notes, usd_each=usd, count=count, usd=round(usd * count, 2)))
    return out


def make_tasks(p, storyboard=None):
    """把预估结果展开成任务列表（每个工具 × 每条），每条带自己的分段；有分镜时把每段文字挂上。"""
    import copy
    sb = storyboard or {}
    out = []
    for x in p:
        for n in range(1, x['count'] + 1):
            segs = attach_beats([dict(s, status='queued') for s in copy.deepcopy(x['segs'])], sb.get('beats'))
            out.append(dict(tool=x['tool'], name=x['name'], n=n, resolution=x['resolution'], duration=x['duration'],
                            ratio=x['ratio'], audio=x['audio'], scope=x.get('scope', False), notes=x['notes'], usd_est=x['usd_each'], status='queued',
                            style=sb.get('style'), segs=segs, **({'ratio_req': x['ratio_req']} if x.get('ratio_req') else {}),
                            **({'endcard': sb['endcard']} if sb.get('endcard') else {})))
    return out


def job_total(p):
    """一次生成的预估合计：各工具费用 + 导演提示词 + 配乐（整单一首，几个工具共用）+ 每条成片的 AI 复核。"""
    music = MUSIC_USD if p and p[0].get('sound') == 'music' and not p[0].get('own_music') else 0   # 用自己的音乐不花钱
    review = sum(review_usd(x['duration']) * x['count'] for x in p)
    return round(sum(x['usd'] for x in p) + music + DIRECT_USD * len(p) + review, 2), music


DEFAULT_MUSIC = 'warm, gentle cinematic instrumental, soft piano and strings, slow tempo'


def plan_estimate(req):
    """看分镜之前的预估：没指定工具时按推荐范围（可灵 / Veo）给最低到最高。"""
    tools = [t for t in (req.get('tools') or []) if t in TOOLS]
    alt = 'seedance' if req.get('resolution', DEFAULT_RES) == '480p' else 'veo'
    cands = [tools] if tools else ([['kling'], [alt]] if int(req.get('image_count') or 0) else [[alt]])
    totals = [job_total(plan(dict(req, tools=c)))[0] for c in cands]
    return min(totals), max(totals)


def resolve_plan(params, choice=None):
    """看完图之后，用户随时可以改设置和分镜文字：这里把“任务里存的”和“页面上最新的”合成最终方案。
    报价和确认都走这一个函数，所以页面显示的价格就是实际提交的价格。choice 里没带的项沿用任务里的。
    返回 dict(params, plan, storyboard, keys, missing, total, …)。"""
    choice = choice or {}
    sb = params.get('storyboard') or {}
    want = choice['tools'] if isinstance(choice.get('tools'), list) else (params.get('tools') or sb.get('tools') or [])
    res = choice.get('resolution') or params.get('resolution', DEFAULT_RES)
    rec, why = recommend_tool(sb['photos'], res) if isinstance(sb.get('photos'), list) and sb.get('tool') else (sb.get('tool'), sb.get('reason'))
    tools = [t for t in want if t in TOOLS] or [rec or 'kling']   # 空列表 = 用 AI 推荐的（清晰度变了推荐可能跟着变）
    n_img = int(params.get('n_images') or 0)
    if 'kling' in tools and not n_img:
        raise ValueError('可灵需要至少 1 张照片')
    own = choice['music_asset'] if 'music_asset' in choice else params.get('music_asset')
    sound = choice.get('sound') if choice.get('sound') in SOUNDS else params.get('sound', 'music')
    if sound != 'music':
        own = None
    req = dict(tools=tools, image_count=n_img, sound=sound, music_asset=own, photos=_hero.photos_of(sb),
               duration=max(3, min(MAX_TOTAL_S, int(choice.get('duration') or params['duration']))),
               resolution=res,
               ratio=choice.get('ratio') or params.get('ratio', 'adaptive'),
               count=choice.get('count') or params.get('count', 1))
    p = plan(req)
    keys = []
    for x in p:
        keys += [s['key'] for s in x['segs'] if s['key'] not in keys]
    beats = dict(sb.get('beats') or {})
    for k, v in (choice.get('beats') or {}).items():
        if isinstance(v, str) and re.fullmatch(r'(None|\d+)-(None|\d+)|tail\d+|\d+to\d+', str(k)):
            beats[k] = v.strip()[:300]   # 清空 = 让 AI 补写
    missing = [k for k in keys if not beats.get(k)]   # 时长变长、换工具多出来的段
    sb2 = dict(sb, beats={k: v for k, v in beats.items() if v})
    if isinstance(choice.get('style'), str):
        sb2['style'] = choice['style'].strip()[:300]
    sb2['endcard'] = endcard_of(params, sb, choice)
    music = None
    if sound == 'music' and not own:
        edited = (choice.get('music_zh') or '').strip()[:200]
        music = edited if edited and edited != sb.get('music_zh') else (sb.get('music') or sb.get('music_zh') or DEFAULT_MUSIC)
        if edited:
            sb2['music_zh'] = edited
    total, music_usd = job_total(p)
    fill = FILL_USD if missing else 0
    newp = dict(params, endcard=choice['endcard'] if isinstance(choice.get('endcard'), bool) else params.get('endcard', False), tools=tools, sound=sound, resolution=req['resolution'], ratio=req['ratio'], duration=req['duration'],
                count=p[0]['count'], est_usd=round(total + fill, 2), storyboard=sb2, music=music, music_asset=own, beats_missing=missing)
    if 'skill_assets' in choice:
        newp['skill_assets'] = choice['skill_assets'] or []
        sb2['skills'] = [x for x in sb.get('skills') or [] if x.get('why') != '素材库'] + [dict(name=x['name'], why='素材库') for x in newp['skill_assets']]
    return dict(rec=[rec, why], hero=_hero.state(sb2, p), params=newp, plan=p, storyboard=sb2, keys=keys, missing=missing, total=newp['est_usd'], music_usd=music_usd, fill_usd=fill,
                direct_usd=round(DIRECT_USD * len(p), 2), review_usd=round(sum(review_usd(x['duration']) * x['count'] for x in p), 2))


def date_line(dates):
    """拍摄日期 → 片尾第二行：同一天「2026年4月3日」，同一月「2026年4月」，同一年「2026年3–4月」，跨年「2025–2026」。"""
    ds = sorted(d for d in dates or [] if isinstance(d, str) and re.fullmatch(r'\d{4}-\d\d-\d\d', d))
    if not ds:
        return ''
    (y0, m0, d0), (y1, m1, d1) = [tuple(int(x) for x in d.split('-')) for d in (ds[0], ds[-1])]
    if y0 != y1:
        return f'{y0}–{y1}'
    if m0 != m1:
        return f'{y0}年{m0}–{m1}月'
    return f'{y0}年{m0}月{d0}日' if d0 == d1 else f'{y0}年{m0}月'


def endcard_of(params, sb, choice):
    """片尾字卡：默认关（用户 2026-12-20 定），分镜卡上勾了才打；片名用分镜标题（页面上能改），第二行是拍摄日期。没开返回 None。"""
    on = choice['endcard'] if isinstance(choice.get('endcard'), bool) else params.get('endcard', False)
    if not on:
        return None
    title = choice['endcard_title'] if isinstance(choice.get('endcard_title'), str) else (sb.get('endcard') or {}).get('title', sb.get('title'))
    title = re.sub(r'\s+', ' ', str(title or '')).strip()[:30]
    return dict(title=title, line=date_line(params.get('photo_dates'))) if title else None


def confirm_plan(params, choice=None):
    """确认分镜 → 生成任务。Vercel 的 /api/confirm 和 Mac 的“跳过分镜”共用。"""
    r = resolve_plan(params, choice)
    why = _hero.block_reason(r['storyboard'], r['plan'])
    if why:
        raise ValueError(why)
    r['params'].pop('photo_previews', None)
    return r['params'], make_tasks(r['plan'], r['storyboard']), r['total']


def estimate(req, max_usd=MAX_JOB_USD_DEFAULT):
    if not [t for t in (req.get('tools') or []) if t in TOOLS]:   # 自动推荐：看分镜前只能给区间
        lo, hi = plan_estimate(req)
        return {'plan': [], 'total': hi, 'range': [lo, hi], 'music_usd': MUSIC_USD if sound_of(req) == 'music' and not req.get('music_asset') else 0,
                'plan_usd': PLAN_USD, 'max': max_usd}
    p = plan(req)
    total, music = job_total(p)
    return {'plan': p, 'total': total, 'music_usd': music, 'direct_usd': round(DIRECT_USD * len(p), 2),
            'review_usd': round(sum(review_usd(x['duration']) * x['count'] for x in p), 2), 'plan_usd': PLAN_USD, 'max': max_usd}

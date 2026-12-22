"""电影化后期：每条成片发布前都过一遍，只在 Mac 上用 ffmpeg 做，不花钱（Shuning 2026-12-19：所有视频花费不变、达到电影级别）。

做什么：
1. 宽银幕：横版、且用户没指定比例（选的是“自适应”）时，裁成 2.39:1。裁切框随时间慢慢移动，
   保住画面最上面的主体（山顶、人头），也尽量留住下面的主体（船、手）——相当于剪辑师的二次构图。
   竖版、方形、或用户自己选了比例的：不裁。
2. 统一调色：略暖、柔和 S 曲线（黑位抬一点、高光收一点）、降一点饱和，几个镜头一个色调。
3. 放大到长边至少 1920，轻锐化；细颗粒 + 很淡的暗角；高码率 H.264（手机都能放）。
声音不在这里动（配乐、环境声在 pipeline.mix_music 里混好）。

来源：宽银幕与三分法构图、统一调色（grade）、胶片颗粒是电影后期的常规做法；2026-12-19 富士山渔港样片验证过参数。
"""
import re, subprocess, tempfile
from pathlib import Path

from pipeline import ffmpeg_bin, probe, _run

SCOPE = 2.39            # 宽银幕比例
SCOPE_MIN_SRC = 1.25    # 原片宽高比至少这么横才裁（4:3、16:9）；更窄的裁了会丢太多
GRADE = ("colortemperature=temperature=6300:mix=0.35,"
         "curves=master='0/0.03 0.25/0.235 0.5/0.5 0.75/0.77 1/0.98',"
         "vibrance=intensity=-0.06,eq=saturation=0.95:contrast=1.02")
LOOK = 'noise=alls=3:allf=t,vignette=angle=PI/9'
LONG_EDGE = 1920


def cuts_in(path, dur):
    """成片里真正换镜头的时刻（秒）：ffmpeg 场景变化检测，相邻两个至少隔 1 秒。"""
    r = subprocess.run([ffmpeg_bin(), '-hide_banner', '-i', str(path), '-vf', "scale=320:-2,select='gt(scene,0.3)',showinfo", '-an', '-f', 'null', '-'],
                       capture_output=True, text=True, timeout=600)
    out = []
    for t in (float(x) for x in re.findall(r'pts_time:([\d.]+)', r.stderr)):
        if 1 <= t <= dur - 1 and (not out or t - out[-1] >= 1):
            out.append(t)
    return out


def _frames(path, t0, t1, W, H, fmt, chain=''):
    raw = subprocess.run([ffmpeg_bin(), '-v', 'error', '-ss', f'{t0:.3f}', '-to', f'{t1:.3f}', '-i', str(path), '-vf',
                          f'fps=2,scale={W}:{H},format={fmt}{chain}', '-f', 'rawvideo', '-'], capture_output=True, timeout=600).stdout
    n = W * H * (3 if fmt == 'rgb24' else 1)
    return [raw[i:i + n] for i in range(0, len(raw) - n + 1, n)]


def _band(path, t0, t1, w, h):
    """一个镜头里每 0.5 秒找一次 2.39 构图带（最上面的主体留住、下面的尽量留住），镜头内平滑。返回 ([(镜头内秒, y 像素)], 裁切高度)。"""
    W, H = 160, 120
    fr = _frames(path, t0, t1, W, H, 'gray', ',edgedetect=low=0.08:high=0.2')
    bh = max(1, min(H, round(H * (w / h) / SCOPE)))   # 2.39 带占的行数
    ys = []
    for k in range(len(fr)):
        win = fr[max(0, k - 1):k + 2]
        rows = [sum(sum(f[r * W:(r + 1) * W]) for f in win) for r in range(H)]
        top_v = max(rows) or 1
        # 最上面的主体（雪山顶、人头）轮廓常常很淡：连续两行超过最大值的 2.5% 就算（天空是 0）。2026-12-19 富士山顶只有最大值的 3%
        faint = [r for r in range(H - 1) if rows[r] > 0.025 * top_v and rows[r + 1] > 0.025 * top_v]
        busy = [r for r in range(H) if rows[r] > 0.12 * top_v] or [H // 2]
        first = min(faint[0] if faint else busy[0], busy[0])
        hi_y = max(0, min(first - round(.08 * H), H - bh))   # 头顶留 8% 天空：贴着画框上沿显得局促
        lo_y = max(0, min(busy[-1] + round(.04 * H) - bh, hi_y))
        ys.append(max(range(lo_y, hi_y + 1), key=lambda y: sum(rows[y:y + bh])))
    ys = ys or [(H - bh) // 2]
    sm = [sum(ys[max(0, k - 2):k + 3]) / len(ys[max(0, k - 2):k + 3]) for k in range(len(ys))]
    return [(k / 2 + .25, y / H * h) for k, y in enumerate(sm)], int(h * bh / H) // 2 * 2


def _expr(pts, top):
    expr = f'{pts[-1][1]:.1f}'
    for (a, y0), (b, y1) in reversed(list(zip(pts, pts[1:]))):
        expr = f'if(lt(t,{b:.2f}),{y0:.1f}+({y1 - y0:.1f})*(t-{a:.2f})/{b - a:.2f},{expr})'
    return f'min({top},max(0,if(lt(t,{pts[0][0]:.2f}),{pts[0][1]:.1f},{expr})))'.replace(',', chr(92) + ',')


def _colour(path, t0, t1):
    """一个镜头的平均 R、G、B 和饱和度（0–255），用来把各镜头的颜色先对齐。"""
    fr = _frames(path, t0, t1, 64, 48, 'rgb24')
    if not fr:
        return None
    n = 0; acc = [0.0, 0.0, 0.0, 0.0]
    for f in fr:
        for i in range(0, len(f), 3):
            r, g, b = f[i], f[i + 1], f[i + 2]
            acc[0] += r; acc[1] += g; acc[2] += b; acc[3] += max(r, g, b) - min(r, g, b); n += 1
    return [x / n for x in acc]


ASS_HEAD = '''[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: T,Hiragino Sans GB,{big},&H00F8FCFD,&H00F8FCFD,&H0046362A,&H64000000,-1,0,0,0,100,100,3,0,1,{line},0,1,{side},{side},{tup},1
Style: S,Hiragino Sans GB,{size},&H00F8FCFD,&H00F8FCFD,&H0046362A,&H64000000,-1,0,0,0,100,100,1,0,1,{line},0,2,{side},{side},{up},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
'''


TITLE_K = .055   # 片名字高（占短边）：下三分之一的小字，不再是压在第 1 镜画面上方 11% 的大字


def subtitles(lines, edges, W, H, cues=None, title=''):
    """每镜一句字幕 → ASS 文本；没有配音的，时间比镜头两头各缩一点，切镜头时字幕不会跨过去。
    有配音的跟着声音出现、显示到声音结束（台词比镜头长、延续到下一镜时字幕也跟过去，不在切点消失），也不再写「谁：」。
    title：开头在左下（下三分之一、字幕上面）打一行小字片名，不挡第 1 镜的人脸。没有内容返回 ''。"""
    ts = lambda x: f'{int(x // 3600)}:{int(x % 3600 // 60):02d}:{x % 60:05.2f}'
    ev = []; busy = 0.0   # busy：上一句配音说到第几秒
    tidy = lambda s: re.sub(r'[{}\\\\\n\r]', ' ', str(s or '')).strip()
    for i, (s, a, b) in enumerate(zip(lines, edges, edges[1:])):
        s = tidy(s); v = cues[i]['voice'] if cues and i < len(cues) else []; t0, t1 = a + .25, b - .15
        if v and s:
            end = a + max(x['at'] + x['dur'] for x in v)
            s = tidy(v[0]['text']); t0 = max(a, a + v[0]['at'] - .08)
            t1 = min(b - .1, end + .6) if end <= b - .1 else end + .2   # 说过了切点：显示到声音结束
        elif busy + .05 > t0 and busy + .55 < t1:   # 上一句还没说完：这一句等它
            t0 = busy + .05
        if v:
            busy = a + max(x['at'] + x['dur'] for x in v)
        if s and b - a > .6:
            ev.append([t0, t1, s])
    for x, y in zip(ev, ev[1:]):   # 前一句延续过来时，下一句出来就让位，不叠两行
        x[1] = max(x[0] + .3, min(x[1], y[0] - .02))
    ev = [f'Dialogue: 0,{ts(t0)},{ts(t1)},S,,0,0,0,,{s}' for t0, t1, s in ev]
    if tidy(title):
        ev.insert(0, f'Dialogue: 1,{ts(.35)},{ts(min(2.8, edges[1] - .2))},T,,0,0,0,,{{\\fad(350,350)}}{tidy(title)}')
    k = min(W, H)
    return ASS_HEAD.format(W=W, H=H, big=round(k * TITLE_K), size=round(k * .062), line=round(k * .005, 1), side=round(W * .06), up=round(H * .06), tup=round(H * .24)) + '\n'.join(ev) + '\n' if ev else ''


END_S = 2.6   # 片尾字卡停留秒数（最后这几秒画面压暗一点，片名淡入，最后 0.6 秒淡出到黑）
end_secs = lambda dur: min(END_S, dur * .3)   # 短片少占一点
# 字放在下三分之一：人头一般在画面中上部，放中间会挡脸（2026-12-20 冰激凌那条实测）


def endcard(card, dur, W, H):
    """片尾字卡 → ASS 文本：片名一行、日期地点一行，居中，淡入淡出。card={title, line}；没有片名返回 ''。
    家庭片的「成品感」一半来自结尾：有名字、有时间，像一部完成的小片子，不像随手录的。"""
    tidy = lambda s: re.sub(r'[{}\\\n\r]', ' ', str(s or '')).strip()[:30]
    title, line = tidy((card or {}).get('title')), tidy((card or {}).get('line'))
    if not title or dur < 5:
        return ''
    ts = lambda x: f'{int(x // 3600)}:{int(x % 3600 // 60):02d}:{x % 60:05.2f}'
    a, k = max(0.0, dur - end_secs(dur)), min(W, H)
    head = ASS_HEAD.format(W=W, H=H, big=round(k * .11), size=round(k * .062), line=round(k * .004, 1), side=round(W * .06), up=round(H * .06), tup=round(H * .24))
    head = head.replace('[Events]', f'Style: E,Hiragino Sans GB,{round(k * .085)},&H00F8FCFD,&H00F8FCFD,&H0046362A,&H00000000,-1,0,0,0,100,100,8,0,1,0,{round(k * .004, 1)},5,0,0,0,1\n'
                        f'Style: D,Hiragino Sans GB,{round(k * .042)},&H00E0E8EE,&H00E0E8EE,&H0046362A,&H96000000,0,0,0,0,100,100,4,0,1,{round(k * .002, 1)},{round(k * .003, 1)},5,0,0,0,1\n\n[Events]')
    ev = [f'Dialogue: 2,{ts(a + .2)},{ts(dur)},E,,0,0,0,,{{\\fad(500,500)\\pos({W // 2},{round(H * .78)})}}{title}']
    if line:
        ev.append(f'Dialogue: 2,{ts(a + .5)},{ts(dur)},D,,0,0,0,,{{\\fad(500,500)\\pos({W // 2},{round(H * .78 + k * .095)})}}{line}')
    return head + '\n'.join(ev) + '\n'


def end_filters(card, dur, W, H, td):
    """片尾字卡要加的 ffmpeg 滤镜：最后几秒压暗 + 字 + 结尾淡出到黑。没有字卡返回 []。"""
    text = endcard(card, dur, W, H)
    if not text:
        return []
    a = Path(td) / 'end.ass'; a.write_text(text, encoding='utf-8'); s = max(0.0, dur - end_secs(dur))
    return [f"drawbox=c=black@0.35:t=fill:enable='gte(t,{s:.3f})'", f'ass={a}:fontsdir=/System/Library/Fonts', f'fade=t=out:st={max(0, dur - .6):.3f}:d=0.6']


SHARPEN = 'unsharp=5:5:0.6:5:5:0'   # 只锐化亮度：720p 放大到 1080p 后线条发软，补回一点；色度不动，不出彩边


def shot_edges(cuts, dur, n, secs=None):
    """镜头边界 [0, 切点..., dur]。切点数和镜头数 n 对不上时（某个接缝没记上切点），按每镜的计划秒数 secs 等比推算；
    连 secs 都没有就平均分。返回 (edges, 是否推算的)。以前对不上就整片不加字幕和配音。"""
    cuts = sorted(c for c in cuts or [] if 0 < c < dur)
    if not n or len(cuts) == n - 1:
        return [0.0] + cuts + [dur], False
    secs = [float(x or 0) for x in secs or []]
    if len(secs) != n or not all(x > 0 for x in secs):
        secs = [1.0] * n
    tot, at, out = sum(secs), 0.0, [0.0]
    for x in secs[:-1]:
        at += x; out.append(round(at / tot * dur, 3))
    return out + [dur], True


def finish_plain(src, out, cuts=None, task=None, edge=LONG_EDGE, crf=17):
    """动画用的后期：颜色和画风一点不动，只放大（放大时轻锐化）、烧字幕和片名、淡入淡出、混进台词和音效。这是整条片子唯一一次有损编码。
    task：subs 每镜字幕 / cues 每镜声音 / title 片名 / fades 哪几镜从黑里进来 / twos 一拍二（每秒 12 张画，手绘动画的顿挫感；默认关）/ segs 每镜计划秒数（推算切点用）。"""
    task = task or {}; subs = task.get('subs') or []; cues = task.get('cues') or []
    info = probe(src); w, h, dur = info['w'], info['h'], info['dur']
    if not (w and h and dur):
        raise ValueError('读不出视频尺寸')
    k = max(1, edge / max(w, h)); W, H = round(w * k / 2) * 2, round(h * k / 2) * 2
    n = len(cues) or len(subs) or len(task.get('segs') or []) or len(cuts or []) + 1
    edges, guessed = shot_edges(cuts, dur, n, [x.get('duration') for x in task.get('segs') or []])
    n = len(edges) - 1; fits = lambda x: len(x) == n
    sharp = k > 1.2   # 720p → 1080p 这种放大才锐化；1080p 不动
    f = (['fps=12', f'fps={info["fps"] or 24}'] if task.get('twos') else []) + [f'scale={W}:{H}:flags=lanczos'] + ([SHARPEN] if sharp else []) + ['setsar=1']
    for i in task.get('fades') or []:
        if 0 < i < n:
            a = edges[i]; f += [f"fade=t=out:st={a - .4:.3f}:d=0.4:enable='between(t,{a - .4:.3f},{a:.3f})'", f"fade=t=in:st={a:.3f}:d=0.4:enable='between(t,{a:.3f},{a + .42:.3f})'"]
    f += ['fade=t=in:st=0:d=0.3', f'fade=t=out:st={max(0, dur - .6):.3f}:d=0.6']
    with tempfile.TemporaryDirectory() as td:
        over = []
        if cues and fits(cues):
            from sound import mix, settle
            cues, over = settle(cues, edges)
        text = subtitles(subs if fits(subs) else [''] * n, edges, W, H, cues if fits(cues) else None, task.get('title') or '')
        if text:
            a = Path(td) / 's.ass'; a.write_text(text, encoding='utf-8')
            f.append(f'ass={a}:fontsdir=/System/Library/Fonts')
        snd = None
        if cues and fits(cues):
            snd = mix(src if info['audio'] else None, cues, edges, dur, Path(td) / 'mix.wav', td)
        au = ['-map', '1:a', '-c:a', 'aac', '-b:a', '192k'] if snd else ['-map', '0:a?', '-c:a', 'copy']
        _run(['-v', 'error', '-i', str(src), *(['-i', str(snd)] if snd else []), '-vf', ','.join(f + ['format=yuv420p']), '-map', '0:v', *au, '-c:v', 'libx264', '-preset', 'slow' if edge >= LONG_EDGE else 'veryfast', '-crf', str(crf),
              '-profile:v', 'high', '-maxrate', '16M', '-bufsize', '32M', '-movflags', '+faststart', str(out)], timeout=1800)
    return dict(scope=False, size=f'{W}×{H}', shots=n, plain=True, subs=bool(text) and fits(subs), voiced=bool(snd), sharp=sharp, guessed_cuts=guessed, over=[[i, round(x, 1), i == n - 1] for i, x in over])


def finish(src, out, scope=False, cuts=None, card=None):
    """src → out（不能同名）。按切点分镜头：每个镜头自己的宽银幕构图（不跨切点平滑）、颜色先对齐到整片平均，再统一调色。
    返回说明 dict(scope=是否裁了宽银幕, size='宽×高', shots=镜头数)。"""
    info = probe(src)
    w, h, dur = info['w'], info['h'], info['dur']
    if not (w and h and dur):
        raise ValueError('读不出视频尺寸')
    cut = scope and w / h >= SCOPE_MIN_SRC
    cuts = cuts_in(src, dur) if cuts is None else [c for c in cuts if 0.5 <= c <= dur - 0.5]   # 拼接时记下的切点最准；老成片才靠检测
    edges = [0.0] + sorted(cuts) + [dur]
    shots = list(zip(edges, edges[1:]))
    cols = [_colour(src, a, b) for a, b in shots]
    have = [(c, b - a) for c, (a, b) in zip(cols, shots) if c]
    tgt = [sum(c[i] * d for c, d in have) / sum(d for _, d in have) for i in range(3)] + [max(c[3] for c, _ in have)] if have else None   # 颜色往平均靠；饱和度只往高的靠，不把哪个镜头拉灰
    ch = h
    if cut:
        bands = [_band(src, a, b, w, h) for a, b in shots]; ch = bands[0][1]
    long = max(w, ch)
    k = LONG_EDGE / long if long < LONG_EDGE else 1
    W, H = round(w * k / 2) * 2, round(ch * k / 2) * 2
    fl = [f'[0:v]split={len(shots)}' + ''.join(f'[s{i}]' for i in range(len(shots)))]
    for i, (a, b) in enumerate(shots):
        f = [f'trim=start={a:.4f}:end={b:.4f}', 'setpts=PTS-STARTPTS']
        if cut:
            f.append(f'crop={w}:{ch}:0:{_expr(bands[i][0], h - ch)}')
        c = cols[i]
        if c and tgt:   # 各通道增益 + 饱和度往整片平均靠，限制在 ±12% 以内（只对齐，不改风格）
            g = [max(.88, min(1.12, tgt[j] / max(1, c[j]))) for j in range(3)]
            sat = max(.85, min(1.15, tgt[3] / max(1, c[3])))
            f.append(f'colorchannelmixer=rr={g[0]:.3f}:gg={g[1]:.3f}:bb={g[2]:.3f},eq=saturation={sat:.3f}')
        f.append(f'scale={W}:{H}:flags=lanczos' + (',unsharp=5:5:0.35' if k > 1 else ''))
        fl.append(f'[s{i}]' + ','.join(f) + f',setsar=1[v{i}]')
    with tempfile.TemporaryDirectory() as td:
        end = end_filters(card, dur, W, H, td)
        fl.append(''.join(f'[v{i}]' for i in range(len(shots))) + f'concat=n={len(shots)}:v=1:a=0,{GRADE},{LOOK},' + ''.join(x + ',' for x in end) + 'format=yuv420p[v]')
        _run(['-v', 'error', '-y', '-i', str(src), '-filter_complex', ';'.join(fl), '-map', '[v]', '-map', '0:a?',
              '-c:v', 'libx264', '-preset', 'slow', '-crf', '18', '-maxrate', '16M', '-bufsize', '32M',
              '-c:a', 'copy', '-movflags', '+faststart', str(out)], timeout=1800)
    return dict(scope=bool(cut), size=f'{W}×{H}', shots=len(shots), end=bool(end))


def finish_inplace(path, scope=False, log=print, cuts=None, task=None):
    """就地做后期；出错就保留原片（成片已经付过钱，后期失败不能让它丢掉）。返回说明或 None。"""
    path = Path(path); tmp = path.with_name(path.stem + '_cine.mp4')
    try:
        r = finish_plain(path, tmp, cuts, task) if (task or {}).get('anime') else finish(path, tmp, scope, cuts, (task or {}).get('endcard'))
        if r.get('subs') is False and any((task or {}).get('subs') or []):
            task['warn'] = '字幕没能加上（镜头数和切点对不上），画面是完整的'
        for i, x, last in r.get('over') or []:
            from sound import over_note
            old = task.get('warn') or ''
            if x >= .3 and f'第 {i + 1} 镜台词比镜头长' not in old:   # 0.3 秒以内听不出来；出片前已经提醒过的不重复
                task['warn'] = '；'.join(w for w in (old, over_note(i, x, last)) if w)
        if not probe(tmp)['dur']:
            raise RuntimeError('后期输出不是视频')
        tmp.replace(path)
        return r
    except Exception as e:
        log('电影化后期失败，发原片', path.name, str(e)[:160])
        tmp.unlink(missing_ok=True)
        try:   # 原片如果是拼接留下的无损中间文件，手机放不了：转成普通 H.264 再发
            from pipeline import deliverable
            deliverable(path)
        except Exception as e2:
            log('无损中间文件转码失败', path.name, str(e2)[:160])
        return None

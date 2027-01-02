"""分段接力生成（只在 Mac 上运行；Mac 取件员 worker.py 和本机版 server.py 共用）。

为什么分段：
- 各工具单次时长有上限（Veo 8 秒、可灵 15 秒），只提交一次达不到要的总时长；
- 一次给 3 张以上照片时，模型只认首尾两张（或只当“参考”），中间的照片经常不出现。
做法（段落由 api/_core.segments 规划）：
- 照片按顺序两两作首尾帧：图1→图2、图2→图3……每张照片都一定出现在画面里；
- 时长还不够，就从上一段视频的最后一帧接着生成；
- 最后用 ffmpeg 把各段拼成一条。

防扣费规则（与原来一致）：
- 每段提交前写 submitting，拿到任务 ID 立刻写回；提交失败不重试；
- 重启后：有任务 ID 的段继续查询；停在 submitting 且没有 ID 的标 unknown，不重提；
- 某段失败后，还没提交的段一律不再提交（不再继续花钱），已在跑的段等它结束以便记下费用。
"""
import os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

from _core import segments, strip_duration_words, RATIO_VAL
from _compass import crop_to, image_size, is_draft, is_internal
from _qc import free as free_tool

TASK_FINAL = ('done', 'failed', 'unknown', 'error', 'timeout')
SEG_BAD = ('failed', 'unknown')
SEG_TIMEOUT_S = 90 * 60
ANIME_PARALLEL = 4        # 动画镜头多：同时最多生成几镜
# 难的一段先拍：3 段以上、剩下的段还要花 ≥ $1 时，先只拍最可能出错的那段，AI 看过没大问题再拍其余；
# 有严重问题就停下来（任务状态 held）问用户：继续拍完，还是先不拍（剩下的段不扣钱）。
# 2026-12-22：动画也先试拍；动画用免费工具（Muse 我的账号）时不看金额；免费工具试拍有严重问题先按问题改提示词自动重拍一次，还不行再停下来问。
SCOUT_MIN_SEGS = 3
SCOUT_MIN_REST_USD = 1.0


def scout_pick(t, photos=()):
    """选最可能出错的一段（段号）；不值得先试的返回 None。风险：画面里人多 > 每秒动作多 > 时长长。"""
    segs = t.get('segs') or []
    free = free_tool(t.get('tool'))   # 我的 Muse：省的是每周额度和等的时间，两段以上就先试，不看金额
    if len(segs) < (2 if free else SCOUT_MIN_SEGS) or any(s.get('task_id') for s in segs):
        return None
    total = sum(float(s['duration']) for s in segs) or 1
    cands = [s for s in segs if s.get('first') != 'prev' and not s.get('chain')]   # 要等上一镜的段不能先拍
    if not cands:
        return None
    def risk(s):
        people = sum(int((photos[k] or {}).get('people_count') or (1 if (photos[k] or {}).get('people') else 0))   # 首尾两张图里的人都要演对
                     for k in (s.get('first'), s.get('last')) if isinstance(k, int) and k < len(photos))
        acts = len([x for x in re.split(r'[，,。；;、]|然后|接着|随后', s.get('beat') or '') if len(x.strip()) > 1])
        return people * 2 + acts / max(1.0, float(s['duration'])) * 10 + float(s['duration']) * .1
    pick = max(cands, key=risk)
    if free:
        return pick['i']
    rest = float(t.get('usd_est') or 0) * (1 - float(pick['duration']) / total)
    return pick['i'] if rest >= SCOUT_MIN_REST_USD else None
def seg_timeout(tool):
    """一段最多等多久：Muse 账号的段不设上限（30 天只是防止永远卡在列表里）。"""
    return 30 * 86400 if tool == 'museapp' else SEG_TIMEOUT_S   # Muse 账号：一直等（额度用完会等到恢复），不判超时


ERROR_TIMEOUT_S = 24 * 3600   # 查询/下载一直出错（断网、Compass 余额不足）时最多等这么久：视频已付费，不轻易放弃


# ---------------- ffmpeg ----------------
def ffmpeg_bin():
    for c in (os.environ.get('FFMPEG_BIN'), shutil.which('ffmpeg'), str(Path.home() / '.local/bin/ffmpeg')):
        if c and Path(c).exists():
            return c
    raise RuntimeError('Mac 上没有 ffmpeg：分段拼接需要它（见 README「ffmpeg」）')


def limit_ffmpeg(threads=4):
    """之后启动的 ffmpeg 都走 scripts/ffmpeg_lowcpu.sh：每个最多 threads 个线程、nice 10。
    ffmpeg 默认按核数开线程，几段同时后期时把 15 核全占满（Shuning 2026-12-22）。已经指定了 FFMPEG_BIN 就不动。"""
    wrap = Path(__file__).resolve().parent / 'scripts' / 'ffmpeg_lowcpu.sh'
    if os.environ.get('FFMPEG_BIN') or not wrap.is_file():
        return
    os.environ['FFMPEG_REAL'] = ffmpeg_bin()
    os.environ['FFMPEG_THREADS'] = str(threads)
    os.environ['FFMPEG_BIN'] = str(wrap)


_PROBED = {}


def _run(args, timeout=1800):
    r = subprocess.run([ffmpeg_bin(), '-hide_banner', '-y', *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError('ffmpeg 出错：' + r.stderr.strip().splitlines()[-1][:200] if r.stderr.strip() else 'ffmpeg 出错')
    return r


def probe(path):
    """读宽高、帧率、有没有声音（解析 ffmpeg -i 的输出，不需要 ffprobe）。
    同一个文件没改过就用上次读的：一条片子里同一段会被问十几次，每次都开一个 ffmpeg。"""
    try:
        st = os.stat(path); key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key and key in _PROBED:
        return dict(_PROBED[key])
    r = subprocess.run([ffmpeg_bin(), '-hide_banner', '-i', str(path)], capture_output=True, text=True)
    err = r.stderr
    out = _parse_probe(err)
    if key and out['dur']:
        if len(_PROBED) > 500:
            _PROBED.clear()
        _PROBED[key] = out
    return dict(out)


def _parse_probe(err):
    m = re.search(r'Video:.*?(\d{2,5})x(\d{2,5})', err)
    f = re.search(r'([\d.]+) fps', err)
    d = re.search(r'Duration: (\d+):(\d+):([\d.]+)', err)
    c = re.search(r'Video: (\w+)', err)
    return dict(codec=c.group(1) if c else None, w=int(m.group(1)) if m else None, h=int(m.group(2)) if m else None,
                fps=float(f.group(1)) if f else 24.0, audio='Audio:' in err,
                dur=(int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))) if d else None)


def last_frame(path):
    """视频最后一帧（JPEG 字节），作为下一段的首帧。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / 'last.jpg'
        _run(['-v', 'error', '-sseof', '-0.25', '-i', str(path), '-frames:v', '1', '-update', '1', '-q:v', '2', str(out)])
        if not out.exists():   # 极短的视频 -sseof 可能取不到，退回整段解码取最后一帧
            _run(['-v', 'error', '-i', str(path), '-update', '1', '-q:v', '2', str(out)])
        return out.read_bytes()


def frame_at(path, t, edge=1280):
    """截取第 t 秒的画面（JPEG 字节，最长边 edge）。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / 'f.jpg'
        _run(['-v', 'error', '-ss', f'{max(0, t):.3f}', '-i', str(path), '-frames:v', '1', '-update', '1', '-vf',
              f"scale='if(gt(iw,ih),min({edge},iw),-2)':'if(gt(iw,ih),-2,min({edge},ih))'", '-q:v', '6', str(out)], timeout=120)
        return out.read_bytes() if out.exists() else None


def _yavg(path, fps, chain):
    """逐帧 YAVG（缩小、灰度后）；chain 里加 tblend 就是相邻帧的运动量。"""
    r = subprocess.run([ffmpeg_bin(), '-v', 'error', '-i', str(path), '-vf',
                        f'fps={fps},scale=320:-2,format=gray{chain},signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-',
                        '-f', 'null', '-'], capture_output=True, text=True, timeout=600)
    return [float(x) for x in re.findall(r'YAVG=([\d.]+)', r.stdout)]


XFADE = 0.25        # 接缝处 6 帧的极短溶接：把残余的小跳变抹平，不像“转场特效”
TAIL_MAX = 0.5      # 段尾“停住”的帧最多剪掉 0.5 秒
HEAD_MAX = 3        # 段首和上一段末帧重复 / 起步前静止的帧最多剪 3 帧
RAMP = 1.0          # 亮度差在下一段开头 1 秒内渐变消掉


def seam_plan(paths, fps):
    """量每段的运动和亮度，决定接缝怎么修：段尾剪掉停住的帧、段首剪掉重复帧、下一段开头补亮度差。
    做法来自转场 skill 的「拼接后处理」：卡顿处剪 2–3 帧、只对后一段做一次单向调色、在动作中间切。"""
    plan = []
    for i, p in enumerate(paths):
        mo, br = _yavg(p, fps, ',tblend=all_mode=difference'), _yavg(p, fps, '')
        n = len(br)
        if n < 2:
            plan.append(dict(n=n, head=0, tail=0, gain=0.0, br=br)); continue
        mid = sorted(mo[len(mo) // 4: 3 * len(mo) // 4] or mo)
        still = max(0.3, 0.2 * mid[len(mid) // 2])
        keep = max(int(fps), n // 2)        # 剪完至少留一秒、至少留一半
        head = tail = 0
        if i > 0:
            while head < HEAD_MAX and head < len(mo) and mo[head] < still:
                head += 1
        if i < len(paths) - 1:
            # 段尾常见两种：减速停住到末帧；或者先停住几帧、最后几帧猛地跳到锁定的末帧。
            # 在最后 0.5 秒里找最早的一段「连续 ≥2 帧没动」，从它开始剪到段尾（停住和猛跳一起去掉）
            lo = max(0, len(mo) - int(TAIL_MAX * fps))
            for r in range(lo, len(mo) - 1):
                if mo[r] < still and mo[r + 1] < still:
                    tail = n - 1 - r
                    break
            else:
                tail = 1 if mo and mo[-1] < still else 0
        if n - head - tail < keep:
            head = tail = 0
        plan.append(dict(n=n, head=head, tail=tail, gain=0.0, br=br))
    for a, b in zip(plan, plan[1:]):
        if a['n'] < 2 or b['n'] < 2:
            continue
        ea = a['br'][a['n'] - a['tail'] - 4: a['n'] - a['tail']] or a['br'][-4:]
        sb = b['br'][b['head']: b['head'] + 4]
        d = sum(ea) / len(ea) - sum(sb) / len(sb)
        if abs(d) > 2:
            b['gain'] = max(-0.08, min(0.08, d / 255))
    return [dict(head=x['head'], tail=x['tail'], gain=round(x['gain'], 4), dur=max(0, x['n'] - x['head'] - x['tail']) / fps) for x in plan]


def frames_every(path, fps=4, edge=1024, most=90):
    """一次解码抽出全部帧：[(秒, JPEG)]，取每个间隔的中间那一刻；太长就放稀到 most 帧。
    秒数用这一帧自己的时间戳，不按序号推算：推算的在长片上平均早 0.2 秒、最多早 0.6 秒，接缝后的画面被标成接缝前，
    AI 复核因此报出不存在的「闪回」（2026-12-20，三个模型的同一条动画都中招，白重做了两段）。"""
    dur = probe(path)['dur'] or 0
    if not dur:
        return []
    fps = min(fps, most / dur)
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run([ffmpeg_bin(), '-hide_banner', '-nostats', '-v', 'info', '-i', str(path), '-an', '-vf',
                            f"select='gte(t,(selected_n+.5)/{fps:.6f}-.0005)',showinfo,scale='if(gt(iw,ih),min({edge},iw),-2)':'if(gt(iw,ih),-2,min({edge},ih))'",
                            '-fps_mode', 'passthrough', '-q:v', '4', str(Path(td) / '%04d.jpg')], capture_output=True, text=True, errors='replace', timeout=300)
        ts = [float(x) for x in re.findall(r'Parsed_showinfo.*? pts_time:\s*([\d.]+)', r.stderr)]
        fs = sorted(Path(td).glob('*.jpg'))
        if r.returncode or len(ts) != len(fs):
            raise RuntimeError(f'抽帧失败：{r.stderr[-200:]}' if r.returncode else f'抽帧的时间和画面对不上（{len(ts)} / {len(fs)}）')
        return [(round(t, 2), f.read_bytes()) for t, f in list(zip(ts, fs))[:most]]


def cut_seams(segs):
    """每个接缝是不是真的换镜头：后一段从一张照片重新开始、而前一段没有落在这张照片上（Muse 换场面）。
    真换镜头要干净硬切：两段画面不同，溶接会叠出残影（2026-12-19 富士山渔港：叠出两座富士山）。"""
    isk = lambda k: isinstance(k, int) and not isinstance(k, bool)
    return [isk(b.get('first')) and a.get('last') != b['first'] for a, b in zip(segs, segs[1:])]


LOSSLESS = ['-c:v', 'libx264', '-preset', 'veryfast', '-qp', '0']   # 中间文件：无损（后面还要做后期，只在最后有损编码一次）
DELIVER = ['-c:v', 'libx264', '-preset', 'medium', '-crf', '18']      # 直接给手机看的：可播放的 H.264


def is_lossless(path):
    """是不是 stitch(lossless=True) 出来的无损中间文件（High 4:4:4 Predictive，很多手机放不了）。"""
    r = subprocess.run([ffmpeg_bin(), '-hide_banner', '-i', str(path)], capture_output=True, text=True)
    return bool(re.search(r'Video: h264 \(High 4:4:4', r.stderr))


def deliverable(path):
    """无损中间文件 → 就地转成手机能放的 H.264（后期失败、要直接发片时用）。不是无损的不动。"""
    path = Path(path)
    if not is_lossless(path):
        return path
    tmp = path.with_name(path.stem + '_play.mp4')
    try:
        _run(['-v', 'error', '-i', str(path), '-map', '0:v', '-map', '0:a?', *DELIVER, '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart', str(tmp)])
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def stitch(paths, out, audio=True, smooth=True, cuts=None, times=None, lossless=False, every=False):
    """按顺序拼接；各段统一成第一段的尺寸和帧率（不同尺寸会等比缩放并补边），声音统一 48k 立体声。
    smooth：多段时按 seam_plan 修接缝（剪停住的帧、补亮度差、0.25 秒极短溶接）；量不出来就退回直接拼。
    smooth='trim'（动画）：只剪段尾停住的帧，每个接缝都硬切、不溶接、不补亮度；每个接缝都记切点。
    cuts：每个接缝是否真换镜头（cut_seams）；真换镜头的接缝硬切、不补亮度。
    times：传一个空列表进来，拼完后里面是成片里每一刀硬切的时刻（秒），给电影化后期分镜头用。every=True 时每个接缝都记。
    lossless：后面还要做后期时，中间文件用无损编码（qp 0），只在后期最后有损一次；成片直接发的不要用。"""
    enc = LOSSLESS if lossless else DELIVER
    if smooth == 'trim':
        cuts, every = [True] * len(paths), True
    if smooth and len(paths) > 1:
        try:
            return _stitch_smooth(paths, out, audio, cuts, times, enc, trim_only=smooth == 'trim')
        except Exception as e:  # 退回直接拼也要留下原因，不然接缝没修只能靠猜（2027-01-01）
            print(f'[stitch] 修接缝失败，退回直接拼：{type(e).__name__}: {str(e)[-600:]}', file=sys.stderr, flush=True)
    return _stitch_plain(paths, out, audio, [True] * len(paths) if every else cuts, times, enc)


def _stitch_smooth(paths, out, audio, cuts=None, times=None, enc=DELIVER, trim_only=False):
    infos = [probe(p) for p in paths]
    W, H = infos[0]['w'] // 2 * 2, infos[0]['h'] // 2 * 2
    fps = infos[0]['fps']
    use_audio = audio and all(i['audio'] for i in infos)
    plan = seam_plan(paths, fps)
    cuts = list(cuts or []) + [False] * len(paths)
    for i in range(1, len(paths)):
        if cuts[i - 1] or trim_only:
            plan[i]['gain'] = 0.0   # 两个不同的镜头，不用对齐亮度
    if trim_only:   # 动画：每镜从自己的首帧开始，段首不剪；只剪段尾停住的帧
        for s in plan:
            s['dur'] += s['head'] / fps; s['head'] = 0
    x = min(XFADE, *(s['dur'] * 0.3 for s in plan))
    args, fl = [], []
    for i, (p, s) in enumerate(zip(paths, plan)):
        args += ['-i', str(p)]
        st, en = s['head'] / fps, s['head'] / fps + s['dur']
        eq = f",eq=brightness='{s['gain']}*max(0,1-t/{RAMP})':eval=frame" if s['gain'] else ''
        fl.append(f'[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,'
                  f'setsar=1,fps={fps},format=yuv420p,trim=start={st:.4f}:end={en:.4f},setpts=PTS-STARTPTS{eq},settb=AVTB[v{i}]')
        if use_audio:
            fl.append(f'[{i}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=start={st:.4f}:end={en:.4f},asetpts=PTS-STARTPTS,apad=whole_dur={s["dur"]:.4f}[a{i}]')
    v, a, off = '[v0]', '[a0]', plan[0]['dur']   # off：已拼好部分的长度
    for i in range(1, len(paths)):
        if cuts[i - 1]:
            if times is not None:
                times.append(round(off, 3))
            fl.append(f'{v}[v{i}]concat=n=2:v=1:a=0[x{i}]'); off += plan[i]['dur']
            if use_audio:
                fl.append(f'{a}[a{i}]concat=n=2:v=0:a=1[y{i}]')
        else:
            fl.append(f'{v}[v{i}]xfade=transition=fade:duration={x:.4f}:offset={off - x:.4f}[x{i}]'); off += plan[i]['dur'] - x
            if use_audio:
                fl.append(f'{a}[a{i}]acrossfade=d={x:.4f}[y{i}]')
        v = f'[x{i}]'
        if use_audio:
            a = f'[y{i}]'
    maps = ['-map', v] + (['-map', a, '-c:a', 'aac', '-b:a', '192k'] if use_audio else ['-an'])
    _run([*args, '-filter_complex', ';'.join(fl), *maps, *enc, '-movflags', '+faststart', str(out)])
    return out


def _stitch_plain(paths, out, audio=True, cuts=None, times=None, enc=DELIVER):
    infos = [probe(p) for p in paths]
    W, H = infos[0]['w'] // 2 * 2, infos[0]['h'] // 2 * 2
    fps = infos[0]['fps']
    use_audio = audio and all(i['audio'] for i in infos)
    args, fl, cat = [], [], ''
    for i, p in enumerate(paths):
        args += ['-i', str(p)]
        fl.append(f'[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,'
                  f'setsar=1,fps={fps},format=yuv420p[v{i}]')
        cat += f'[v{i}]'
        if use_audio:
            fl.append(f'[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}]')
            cat += f'[a{i}]'
    fl.append(f'{cat}concat=n={len(paths)}:v=1:a={1 if use_audio else 0}[v]' + ('[a]' if use_audio else ''))
    maps = ['-map', '[v]'] + (['-map', '[a]', '-c:a', 'aac', '-b:a', '192k'] if use_audio else ['-an'])
    _run([*args, '-filter_complex', ';'.join(fl), *maps, *enc, '-movflags', '+faststart', str(out)])
    if times is not None:
        times.clear(); at = 0.0
        for k, inf in enumerate(infos[:-1]):
            at += inf['dur'] or 0
            if (cuts or [False] * len(paths))[k]:
                times.append(round(at, 3))
    return out


# ---------------- 剪辑点踩在音乐重拍上（$0） ----------------
ONSET_HZ = 100          # 起音强度每秒 100 个点（10 毫秒一格）
BEAT_WIN = 0.05         # 剪辑点前后 50 毫秒内有重拍就算踩上
MAX_SHIFT = 0.8         # 音乐最多往后挪这么多秒去对剪辑点（约一拍多一点，听不出来）
BEAT_CLEAR = 6.0        # 重拍比平均起音强多少倍才算“有节拍”（2026-12-20 量过：8 首真配乐 6.7–10.5，白噪音 5.2，长音铺底 3.1）


def onsets(path):
    """音乐的起音强度曲线（每 10 毫秒一个值，0–1）：鼓点、重音、和弦换的地方高。纯 Python，不靠 numpy。"""
    import array
    raw = subprocess.run([ffmpeg_bin(), '-v', 'error', '-i', str(path), '-ac', '1', '-ar', '8000', '-f', 's16le', '-'], capture_output=True, timeout=120).stdout
    a = array.array('h'); a.frombytes(raw[:len(raw) // 2 * 2])
    hop = 8000 // ONSET_HZ; env = []
    for i in range(0, len(a) - hop, hop):
        seg = a[i:i + hop]; env.append(sum(x * x for x in seg[::2]) ** 0.5)
    flux = [0.0] + [max(0.0, env[k] - env[k - 1]) for k in range(1, len(env))]   # 只看“突然变响”
    top = sorted(flux)[int(len(flux) * .98)] if flux else 0
    mean = sum(flux) / len(flux) if flux else 0
    if not top or top < BEAT_CLEAR * mean:   # 没有明显节拍（铺底长音、噪音）：不挪，免得假装踩上了
        return []
    return [min(1.0, x / top) for x in flux]


def beat_offset(curve, cuts, dur):
    """音乐往后挪几秒，能让最多的剪辑点踩在重拍上。返回 (秒数, 踩上几处)；挪了也没多踩上就不挪。"""
    cuts = [c for c in cuts or [] if 0.5 < c < dur - 0.5]
    if not cuts or not curve:
        return 0.0, 0
    w = int(BEAT_WIN * ONSET_HZ)
    def at(t):   # 窗口里最强的那一拍，离剪辑点越远打折越多（落在正中最好）
        k = int(round(t * ONSET_HZ))
        return max([curve[j] * (1 - abs(j - k) / (2 * w + 2)) for j in range(max(0, k - w), min(len(curve), k + w + 1))] or [0])
    def score(d):
        v = [at(c + d) for c in cuts]; return sum(v), sum(1 for x in v if x >= .4)
    base = score(0.0); best = (0.0, base)
    for i in range(1, int(MAX_SHIFT * ONSET_HZ) + 1):
        d = i / ONSET_HZ; s = score(d)
        if s[1] > best[1][1] or (s[1] == best[1][1] and s[0] > best[1][0] + 1e-6 and best[0]):
            best = (d, s)
    return (best[0], best[1][1]) if best[1][1] > base[1] else (0.0, base[1])


MUSIC_LUFS, AMBIENT_LUFS, AMBIENT_VOICED = -16, -24, -17   # 配乐；模型自带的环境声（浪声、风声）比配乐低 8 LU，听得见（以前 -30，几乎听不见）
# AMBIENT_VOICED：后面还要和台词混一次，sound.mix 会把整条「配乐 + 环境声」再降约 7–8 dB；这里先垫高，最后听到的还是约 -24


def has_voice(t):
    """这条片子后期要不要混台词。"""
    return any(q.get('voice') for q in t.get('cues') or [])


def lufs(path, pre='', start=0.0, dur=None):
    """整段的响度（LUFS，ebur128 先量一遍）；静音返回 None。pre：量之前先过的滤镜。"""
    cut = (['-ss', f'{start:.3f}'] if start else []) + (['-t', f'{dur:.3f}'] if dur else [])
    r = subprocess.run([ffmpeg_bin(), '-hide_banner', *cut, '-i', str(path), '-vn', '-af', (pre + ',' if pre else '') + 'ebur128', '-f', 'null', '-'],
                       capture_output=True, text=True, timeout=300)
    m = re.findall(r'I:\s+(-?[\d.]+) LUFS', r.stderr or '')
    v = float(m[-1]) if m else None
    return v if v is not None and v > -70 else None


def mix_music(video, music, ext, out, cuts=None, voiced=False):
    """给成片配上整条音乐：音乐不够长就循环，按视频长度截断，开头淡入、结尾淡出，响度统一到 -16 LUFS。
    成片自己带声音时（Muse 免费给的浪声、风声、马达声），定在 -24 LUFS 垫在音乐下面当环境声——电影的“声音质感”一半来自它。
    响度是两遍做的：先量（ebur128），再按量出来的差值线性加减音量 + 峰值限制。不用单遍 loudnorm：
    它对几十秒的短片是“动态”模式，会一会儿推一会儿压，听起来忽大忽小。
    cuts（剪辑点秒数）：把音乐往后挪一点（≤0.8 秒），让剪辑点踩在重拍上——专业剪辑“踩点”，不花钱。
    voiced：后面还要混台词（见 AMBIENT_VOICED）。
    返回 {offset, hits, cuts}：挪了几秒、几个剪辑点踩上了。"""
    info = probe(video); dur = info['dur'] or 10
    fade = min(2.5, dur / 4)
    with tempfile.TemporaryDirectory() as td:
        m = Path(td) / f'music.{ext}'; m.write_bytes(music)
        n = len([c for c in cuts or [] if 0.5 < c < dur - 0.5])
        try:
            off, hits = beat_offset(onsets(m), cuts, dur) if n else (0.0, 0)
        except Exception:   # 读不出节拍就不挪，照常配乐
            off, hits = 0.0, 0
        trim = f'atrim=start={off:.3f},asetpts=PTS-STARTPTS,' if off else ''
        m_l = lufs(m, start=off, dur=dur)
        mus = (f'volume={MUSIC_LUFS - m_l:.2f}dB,' if m_l is not None else '') + \
              f'alimiter=limit=0.84:attack=5:release=80:level=0,afade=t=in:st=0:d=0.6,afade=t=out:st={max(0, dur - fade):.2f}:d={fade:.2f}'
        e_l = lufs(video, 'highpass=f=60') if info['audio'] else None
        if e_l is not None:
            fc = (f'[1:a]aresample=48000,aformat=channel_layouts=stereo,{trim}atrim=0:{dur:.3f},{mus}[m];'
                  f'[0:a]aresample=48000,aformat=channel_layouts=stereo,highpass=f=60,volume={(AMBIENT_VOICED if voiced else AMBIENT_LUFS) - e_l:.2f}dB,alimiter=limit=0.5:level=0[e];'
                  f'[m][e]amix=inputs=2:normalize=0:duration=first[a]')
            _run(['-i', str(video), '-stream_loop', '-1', '-i', str(m), '-filter_complex', fc, '-map', '0:v', '-map', '[a]', '-c:v', 'copy',
                  '-c:a', 'aac', '-b:a', '192k', '-t', f'{dur:.3f}', '-movflags', '+faststart', str(out)])
        else:
            _run(['-i', str(video), '-stream_loop', '-1', '-i', str(m), '-map', '0:v', '-map', '1:a', '-c:v', 'copy',
                  '-af', trim + mus, '-c:a', 'aac', '-b:a', '192k', '-t', f'{dur:.3f}', '-movflags', '+faststart', str(out)])
    return dict(offset=round(off, 2), hits=hits, cuts=n)


def keeps_sound(t):
    """这条成片要不要留模型自己生成的声音：选了原生声音；或者配乐模式下，模型白送环境声（Muse）。选了无声就不留。"""
    from _core import TOOLS
    return bool(t.get('audio')) or (bool(t.get('want_music', t.get('music') == 'ok')) and TOOLS.get(t.get('tool'), {}).get('ambient', False))


def strip_audio(src, out):
    _run(['-i', str(src), '-map', '0:v', '-c:v', 'copy', '-an', '-movflags', '+faststart', str(out)])
    return out


def nearest_ratio(img):
    """多段时“自适应”要定死成一个比例，否则各段画幅会不一样。"""
    w, h = image_size(img)
    return min((k for k in RATIO_VAL if k != 'adaptive'), key=lambda k: abs(RATIO_VAL[k] - w / h))


def target_ratio(t, ratio_req):
    """这条视频要把照片裁成什么比例（数值）；自适应且没有定下来就返回 None（不裁，跟首帧走）。"""
    return RATIO_VAL.get(t.get('ratio_req') or ratio_req) or (RATIO_VAL.get(t.get('ratio')) if t['tool'] == 'veo' else None)


def framed(img, ratio, photo=None):
    """照片裁成视频画幅，避开人。不用裁（或不知道比例）就原样返回。"""
    return crop_to(img, ratio, photo) if img and ratio else img


def segment_prompt(prompt, segs, s, style=None):
    """优先用导演 skill 写好的英文提示词（prompt_en）；没有时：风格 + 本段分镜，或整体故事 + 本段的位置。"""
    if s.get('prompt_en'):
        return s['prompt_en']
    base = strip_duration_words(prompt) or prompt
    k = len(segs)
    beat = s.get('beat')
    if beat:
        txt = (f'画面风格：{strip_duration_words(style)}\n' if style else '') + f'本段画面：{strip_duration_words(beat)}'
        if k > 1:
            txt += ('\n画面紧接上一段的最后一个画面开始。' if s['first'] == 'prev' else '') + '动作和画风与前后段保持连贯。'
        return txt
    if k == 1:
        return base
    start = sum(x['duration'] for x in segs[:s['i']])
    where = (f'画面从图片{s["first"] + 1}开始' if isinstance(s['first'], int) else
             '画面紧接上一段的最后一个画面开始' if s['first'] == 'prev' else '')
    if s['last'] is not None:
        where += f'，自然过渡到图片{s["last"] + 1}结束'
    return (f'{base}\n\n【分段说明】整条视频分 {k} 段拼接，这是第 {s["i"] + 1} 段'
            f'（全片第 {start}–{start + s["duration"]} 秒），{where}。只表现故事里对应这一段的内容，'
            f'动作和画风与前后段保持连贯。')


# ---------------- 主流程 ----------------
def ensure_segs(task, n_img):
    """老任务（分段功能上线前建的）补上 segs：已有任务 ID 的当作一段继续查询。"""
    if task.get('segs'):
        return
    if task.get('task_id'):
        st = task['status'] if task['status'] in ('running', 'submitting', 'done', 'failed', 'unknown') else 'running'
        task['segs'] = [dict(i=0, first=None, last=None, duration=task['duration'], status=st, task_id=task['task_id'],
                             submitted_at=task.get('submitted_at'))]
    else:
        task['segs'] = segments(task['tool'], n_img, int(task['duration']))
    for s in task['segs']:
        s.setdefault('status', 'queued')


class Pipeline:
    def __init__(self, *, base, token, submit, check, get, outdir, publish, log=print, check_s=15, sleep=time.sleep,
                 make_music=None, cine=True, scout=None, scout_fix=None, chain=None):
        """publish(task, local_path, src_url) -> 给页面播放的链接。make_music(prompt, seconds) -> (字节, 扩展名)。
        scout(job_id, 任务, 段) -> 严重问题列表（空 = 没问题）：难的一段先拍完后由它让 AI 看一眼；None = 不先试。
        scout_fix(job_id, 任务, 段, 问题) -> 是否已按问题改好这一段的提示词（用户选「改好这段再试一次」时用）。"""
        self.base, self.token, self.submit, self.check, self.get = base, token, submit, check, get
        self.make_music = make_music
        self.out = Path(outdir); self.publish, self.log = publish, log
        self.check_s, self.sleep = check_s, sleep
        self.cine = cine
        self.scout = scout
        self.scout_fix = scout_fix
        self.chain = chain   # chain(job_id, 任务, 段, 上一镜的视频, images)：动画同场景的镜头，用上一镜真实的最后一帧重画这一镜的开头

    def run(self, job_id, tasks, prompt, ratio_req, images, save, audio=True, n_img=None, music=None, photos=None, alive=None):
        """alive()：每一轮调一次，用户点了停止就由它抛出 worker.Stopped。
        images: 照片字节列表（按顺序）；重启后照片丢失时为 None。save(): 把当前状态写回存储。
        music: 配乐描述；给了就在所有工具出完片后生成一首，统一配到每条成片上。"""
        n_img = len(images) if images is not None else (n_img or 0)
        photos_info = photos or []   # 看图结果（带人头位置），裁照片时避开人
        for t in tasks:
            ensure_segs(t, n_img)
            for s in t['segs']:   # 重启后接着做：重画过的开头还用重画的那张
                c = s.get('chain_frame') or {}
                if images and c.get('used') and Path(c.get('local') or '').is_file():
                    images[s['first']] = Path(c['local']).read_bytes()
            t.setdefault('audio', audio)
            t['want_music'] = bool(music)   # 记在任务上：多单同时跑时共用一个 Pipeline，不能存在 self 上
            if t['status'] == 'scoring':   # 配乐途中重启：回到“等配乐”，重新生成一次
                t['status'] = 'mixing'
            for s in t['segs']:
                if s['status'] == 'submitting' and not s.get('task_id'):
                    s['status'] = 'unknown'
                    s['error'] = '提交途中 Mac 程序中断，是否已建任务未知；为防重复扣费不再重提'
            if (t.get('scout') or {}).get('state') == 'again' and t['status'] not in TASK_FINAL:
                self._reshoot(job_id, t)
            if 'scout' not in t and self.scout and t['status'] not in TASK_FINAL:
                k = scout_pick(t, photos_info)
                t['scout'] = dict(seg=k, state='shooting') if k is not None else dict(state='off')
            if len(t['segs']) > 1 and ratio_req == 'adaptive' and images and not t.get('ratio_req'):
                t['ratio_req'] = nearest_ratio(images[0])
                if t['tool'] == 'seedance':
                    t['ratio'] = t['ratio_req']
            self._sum(t)
        save()
        while True:
            if alive:
                alive()
            busy = False; changed = False
            for t in tasks:
                if t['status'] in TASK_FINAL or t['status'] in ('mixing', 'scoring', 'held'):
                    continue
                busy = True
                changed |= self._step(job_id, t, prompt, ratio_req, images, save, photos_info)
            if changed:
                save()
            if not busy:
                if any(t['status'] == 'mixing' for t in tasks):
                    self._music_phase(tasks, save, music)
                return
            if any(s['status'] == 'running' for t in tasks for s in t.get('segs', [])):
                slow = all(s.get('check_errors', 0) > 20 for t in tasks for s in t.get('segs', []) if s['status'] == 'running')
                self.sleep(self.check_s * (20 if slow else 1))   # 一直出错就放慢到约 5 分钟查一次

    # ---- 单个工具的一轮推进 ----
    def _step(self, job_id, t, prompt, ratio_req, images, save, photos=()):
        segs = t['segs']; changed = False
        free = bool(t.get('anime'))   # 动画每镜各自独立：一镜失败不影响别的镜继续生成
        bad = [] if free else [s for s in segs if s['status'] in SEG_BAD]
        for s in segs:
            if s['status'] == 'running':
                changed |= self._poll(job_id, t, s)
            elif s['status'] == 'queued' and not bad and self._ready(t, s):
                self._submit(t, s, prompt, ratio_req, images, save, photos); changed = True
                if s['status'] in SEG_BAD and not free:
                    bad.append(s)
        if self._scouted(job_id, t):
            return True
        bad = [s for s in segs if s['status'] in SEG_BAD]
        if free and bad:
            if any(s['status'] in ('queued', 'running', 'submitting') for s in segs):
                bad = []
            elif any(s['status'] == 'done' for s in segs):
                bad = [s for s in bad if not self._still(job_id, t, s, images)]; changed = True
        if bad:
            for s in segs:
                if s['status'] == 'queued':
                    s['status'] = 'skipped'; changed = True
            if not any(s['status'] in ('running', 'submitting') for s in segs):
                b = bad[0]; k = len(segs)
                where = f'第 {b["i"] + 1}/{k} 段：' if k > 1 else ''
                done = sum(1 for s in segs if s['status'] == 'done')
                tail = f'（已生成的 {done} 段已计费，存在 Mac 的 outputs 里）' if done else ''
                t.update(status='unknown' if b['status'] == 'unknown' else 'failed',
                         error=f'{where}{b.get("error") or "失败"}{tail}')
                changed = True
        elif all(s['status'] == 'done' for s in segs):
            self._finish(job_id, t); changed = True
        self._sum(t)
        return changed

    def _scouted(self, job_id, t):
        """先拍的那段好了：让 AI 看一眼。有严重问题就把其余的段挂起（held），整条任务停下来等用户决定。返回是否停下。"""
        sc = t.get('scout') or {}
        if sc.get('state') != 'shooting':
            return False
        s = t['segs'][sc['seg']]
        if s['status'] in SEG_BAD:
            sc['state'] = 'ok'; return False   # 试拍那段自己失败了：按原来的失败流程走
        if s['status'] != 'done':
            return False
        try:
            issues = self.scout(job_id, t, s) or []
        except Exception as e:   # 看不了（AI 账号满了等）：不拦着，照常拍完
            issues = []; self.log('试拍那段没检查成，照常继续', job_id, str(e)[:120])
        if not issues:
            sc['state'] = 'ok'; return False
        sc.update(state='ask', issues=issues[:4], at=time.time())
        try:   # 让用户自己看一眼这一段再决定
            sc['url'] = self.publish(dict(t), Path(s['local']), None)
        except Exception as e:
            sc.pop('url', None); self.log('试拍那段传不上去', job_id, str(e)[:120])
        for x in t['segs']:
            if x['status'] == 'queued':
                x['status'] = 'held'
        t['status'] = 'held'; self._sum(t)
        self.log('试拍那段有严重问题，停下来等用户决定', job_id, t['tool'], sc['seg'] + 1, issues[:2])
        return True

    def _reshoot(self, job_id, t):
        """用户看过试拍那段，选了「改好再试一次」：按问题改这一段的提示词，只重拍这一段，拍好再检查一遍。
        改不了（AI 判断改文字没用）就不拍，回到等用户决定，写明原因。"""
        sc = t['scout']; s = t['segs'][sc['seg']]; issues = sc.get('issues') or []
        if s['status'] != 'done':   # 上次已经改好提示词、退回排队了（重启）：接着拍
            sc['state'] = 'shooting'; return
        try:
            fixed = bool(self.scout_fix) and self.scout_fix(job_id, t, s, issues); why = '改提示词解决不了这几个问题，没有重拍、没有用额度。建议先不拍，换照片或改分镜。'
        except Exception as e:
            fixed = False; why = f'提示词没改成，没有重拍、没有用额度：{str(e)[:120]}'; self.log('试拍那段按问题改提示词没成', job_id, str(e)[:120])
        if not fixed:
            sc.update(state='ask', note=why); t['status'] = 'held'
            for x in t['segs']:
                if x['status'] == 'queued':
                    x['status'] = 'held'
            return
        n = sc['tries'] = sc.get('tries', 1) + 1
        if s.get('local') and Path(s['local']).is_file():   # 上一次拍的留一份
            keep = Path(s['local']).with_name(Path(s['local']).stem + f'_scout{n - 1}.mp4'); Path(s['local']).replace(keep); s[f'scout_take{n - 1}'] = str(keep)
        for k in ('task_id', 'local', 'src', 'submitted_at', 'finished_at', 'error', 'check_errors'):
            s.pop(k, None)
        for k in ('url', 'note'):
            sc.pop(k, None)
        s['status'] = 'queued'; sc['state'] = 'shooting'
        self.log('按用户的意思改好提示词，重拍试拍那段', job_id, t['tool'], s['i'] + 1, issues[:2])

    def partial(self, job_id, t):
        """停止时已经拍好的几段：按顺序拼起来给用户看（不配乐、不做后期、不复核），不让拍好的白拍。"""
        p = t['partial']; segs = [s for s in t['segs'] if s['status'] == 'done' and Path(s.get('local') or '').is_file()]
        out = self.out / f'{job_id}_{t["tool"]}_{t.get("n", 1)}_part.mp4'; tmp = out.with_name(out.stem + '_tmp.mp4')
        try:
            if not segs:
                raise ValueError('拍好的片段不在 Mac 上了')
            stitch([s['local'] for s in segs], tmp, audio=False, smooth=False); tmp.replace(out)
            t.update(video=self.publish(t, out, None), local=str(out), actual_duration=round(probe(out)['dur'] or 0, 1))
            p.update(state='done', segs=[s['i'] for s in segs])
        except Exception as e:
            p.update(state='failed', error=str(e)[:160]); self.log('停止后拼已拍好的片段没成', job_id, str(e)[:160])
        finally:
            tmp.unlink(missing_ok=True)

    def _still(self, job_id, t, s, images):
        """这一镜没生成出来：先用分镜图静止代替，片子照样拼出来，用户再单独重做这一镜。"""
        if not images or not isinstance(s.get('first'), int):
            return False
        local = self.out / f'{job_id}_{t["tool"]}_{t["n"]}_seg{s["i"] + 1}.mp4'
        try:
            ref = next(probe(x['local']) for x in t['segs'] if x['status'] == 'done' and x.get('local')); W, H, fps = ref['w'], ref['h'], ref['fps']
            with tempfile.TemporaryDirectory() as td:
                f = Path(td) / 'f.jpg'; f.write_bytes(images[s['first']])
                _run(['-v', 'error', '-loop', '1', '-i', str(f), '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', str(s['duration']), '-vf',
                      f'scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={fps}', '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(local)])
        except Exception as e:
            self.log('静止画面代替也没做成', job_id, s['i'] + 1, str(e)[:120]); return False
        s.update(status='done', still=True, still_why=s.get('error'), local=str(local), finished_at=time.time(), error=None)
        t['warn'] = f'第 {"、".join(str(x["i"] + 1) for x in t["segs"] if x.get("still"))} 镜没生成成功，先用分镜图代替，可以单独重做这一镜'
        return True

    def _ready(self, t, s):
        sc = t.get('scout') or {}
        if sc.get('state') == 'shooting' and s['i'] != sc['seg']:
            return False   # 先拍最难的那段，看过再拍其余的
        if t.get('anime') and sum(x['status'] in ('running', 'submitting') for x in t['segs']) >= ANIME_PARALLEL:
            return False
        if s.get('chain') and s['i'] and t['segs'][s['i'] - 1]['status'] not in ('done',) + SEG_BAD:
            return False   # 等上一镜拍完，用它真实的结尾接（上一镜没拍成就用原来画好的分镜图）
        if s['first'] != 'prev':
            return True
        prev = t['segs'][s['i'] - 1]
        return prev['status'] == 'done' and prev.get('local') and Path(prev['local']).exists()

    def _submit(self, t, s, prompt, ratio_req, images, save, photos=()):
        segs = t['segs']; prev = segs[s['i'] - 1] if s.get('chain') and s['i'] else None
        if prev and self.chain and images and not s.get('chain_frame') and prev['status'] == 'done' and not prev.get('still') and Path(prev.get('local') or '').is_file():
            try:
                self.chain(t, s, prev['local'], images)
            except Exception as e:   # 接不上（连不上 Compass 等）：照旧用画好的分镜图，不挡着出片
                s['chain_frame'] = dict(used=False, why=str(e)[:160])
                self.log('用上一镜真实结尾接没做成，用原来的分镜图', s['i'] + 1, str(e)[:160])
            save()
        fit = lambda k: framed(images[k], target_ratio(t, ratio_req), photos[k] if k < len(photos) else None)
        try:
            imgs = []
            if s['first'] == 'prev':
                imgs.append(last_frame(segs[s['i'] - 1]['local']))
            elif s['first'] is not None or s['last'] is not None:
                if images is None:
                    s.update(status='failed', error='Mac 重启前还没提交这一段，照片已不在，请重新生成'); return
                if s['first'] is not None:
                    imgs.append(fit(s['first']))
            if s['last'] is not None:
                if images is None:
                    s.update(status='failed', error='Mac 重启前还没提交这一段，照片已不在，请重新生成'); return
                imgs.append(fit(s['last']))
        except Exception as e:   # 截帧失败：还没提交，不花钱
            s.update(status='failed', error=f'准备第 {s["i"] + 1} 段首帧出错：{type(e).__name__}: {e}'[:200]); return
        sub = dict(tool=t['tool'], name=t['name'], n=t.get('n', 1), seg=s['i'], ratio=t['ratio'], duration=s['duration'],
                   resolution=t['resolution'], audio=t.get('audio', True))
        s['status'] = 'submitting'
        t['status'] = 'running'
        try:
            save()   # 必须先写库再提交：否则提交途中重启会当成“还没提交”而重复扣费
        except Exception:
            s['status'] = 'queued'   # 还没提交，可以安全重来
            raise
        try:
            tid, err, ratio = self.submit(self.base, self.token, sub, segment_prompt(prompt, segs, s, t.get('style')),
                                          t.get('ratio_req', ratio_req), imgs)
        except Exception as e:   # 网络异常：是否已建任务未知，不重提
            s.update(status='unknown', error=f'提交时网络出错，是否已建任务未知：{type(e).__name__}'); return
        if ratio and ratio != 'auto':
            t['ratio'] = ratio   # Veo 的“自适应”第一段定下横竖后，后面各段跟着用
        if tid:
            now = time.time()
            s.update(task_id=tid, status='running', submitted_at=now, error=None)
            if is_draft(sub):
                s['draft'] = True
            t.setdefault('submitted_at', now); t.setdefault('task_id', tid)
        else:
            s.update(status='failed', error=err)
        save()   # 任务 ID 立刻写库

    def _poll(self, job_id, t, s):
        try:
            r = self.check(self.base, self.token, t['tool'], s['task_id'])
        except Exception as e:
            return self._trouble(t, s, '查询进度', e)
        if r['status'] == 'running':
            if time.time() - (s.get('submitted_at') or time.time()) > seg_timeout(t['tool']):
                s.update(status='unknown', error=f'生成超过 {seg_timeout(t["tool"]) // 60} 分钟仍未完成，请到 Compass 核对')
                return True
            s['check_errors'] = 0; t.pop('warn_retry', None)
            return False
        s['usd_actual'] = r.get('usd')
        if r['status'] == 'failed':
            s.update(status='failed', error=r.get('error') or '生成失败'); return True
        k = len(t['segs'])
        name = f'{job_id}_{t["tool"]}_{t["n"]}' + (f'_seg{s["i"] + 1}' if k > 1 else '_raw')
        local = self.out / f'{name}.mp4'
        try:
            part = local.with_suffix('.part')
            part.write_bytes(self.get(r['video_url']))
            if not probe(part)['dur']:
                raise RuntimeError('下载到的不是视频')
            part.replace(local)
        except Exception as e:
            return self._trouble(t, s, '下载视频', e)
        s['check_errors'] = 0; t.pop('warn_retry', None)
        s.update(status='done', local=str(local), src=r['video_url'], finished_at=time.time(), error=None)
        return True

    def _trouble(self, t, s, what, e):
        """查询/下载暂时出错：视频已经付费，保持 running 稍后再试，超过 24 小时才放弃（任务 ID 仍保留）。"""
        n = s['check_errors'] = s.get('check_errors', 0) + 1
        if time.time() - (s.get('submitted_at') or time.time()) > ERROR_TIMEOUT_S:
            s.update(status='unknown', error=f'{what}连续 24 小时出错，请到 Compass 核对：{str(e)[:120]}')
            return True
        if n in (3, 21):
            t['warn_retry'] = f'{what}暂时出错，正在自动重试（视频已提交，不会重复扣费）'
            self.log(what + '出错', s.get('task_id'), str(e)[:160])
            return True
        return False

    def _finish(self, job_id, t):
        segs = t['segs']
        final = self.out / f'{job_id}_{t["tool"]}_{t["n"]}.mp4'
        src = None
        tmp = final.with_name(final.stem + '_tmp.mp4')   # 先写临时文件再改名：成片要么完整、要么不存在
        try:
            if final.exists() and not all(Path(s['local']).exists() for s in segs):
                pass   # 上次已拼好、分段文件已清理：直接用成片
            elif len(segs) > 1:
                t['status'] = 'stitching'
                ct = []; stitch([s['local'] for s in segs], tmp, audio=keeps_sound(t), cuts=cut_seams(segs), times=ct, smooth='trim' if t.get('anime') else True, lossless=bool(self.cine)); t['cut_times'] = ct
                tmp.replace(final)
                # 分段文件留在 Mac 上（worker.cleanup_cache 30 天后清）：以后只重做其中一段时要用
            else:
                raw = Path(segs[0]['local'])
                info = probe(raw)
                if info['codec'] == 'hevc':   # Seedance 1080p 给的是 10 位 HEVC、码率很高：很多手机浏览器放不了，转成 H.264
                    stitch([raw], tmp, audio=keeps_sound(t)); tmp.replace(final); raw.unlink(missing_ok=True)
                elif not keeps_sound(t) and info['audio']:
                    strip_audio(raw, tmp); tmp.replace(final); raw.unlink(missing_ok=True)
                else:
                    raw.replace(final); src = segs[0].get('src')
                segs[0]['local'] = str(final)
        except Exception as e:
            t.update(status='failed', error=f'各段都生成好了，但拼接出错：{e}（分段文件留在 Mac 的 outputs 里）'[:300])
            self.log('拼接失败', job_id, t['tool'], str(e)[:200])
            return
        t['local'] = str(final)
        if t.get('want_music'):   # 等所有工具都出片后统一配乐再发布
            t['status'] = 'mixing'
            return
        self._publish(t, final, src)

    def _publish(self, t, final, src=None):
        if self.cine:   # 电影化后期：调色、宽银幕、放大、颗粒；失败就发原片
            from finishing import finish_inplace
            for s in t.get('segs') or []:   # 只有一段时原片就是成片：先另存原片，以后重做 / 重拼要用没做过后期的
                if s.get('local') and Path(s['local']) == Path(final) and Path(final).is_file():
                    keep = Path(final).with_name(Path(final).stem + '_seg1.mp4'); part = keep.with_suffix('.part')
                    shutil.copyfile(final, part); part.replace(keep); s['local'] = str(keep)
            r = finish_inplace(final, t.get('scope'), self.log, t.get('cut_times', [] if len(t.get('segs') or []) <= 1 else None), t)
            if r:
                t['cine'] = r; src = None   # 成片变了，不能再用厂商的原始链接
        try:
            t['video'] = self.publish(t, final, src)
        except Exception as e:
            t.update(status='failed', local=str(final), error=f'视频已生成并存在 Mac 上，但上传给手机失败：{type(e).__name__}: {e}'[:300])
            return
        info = probe(final)
        t.update(status='done', local=str(final), finished_at=time.time(), error=None,
                 actual_duration=round(info['dur'], 1) if info['dur'] else None)

    def _music_phase(self, tasks, save, prompt):
        """整单一首配乐，几条成片共用；失败就发布无声版并说明（视频已经付过钱，不能因为配乐丢掉）。"""
        mixing = [t for t in tasks if t['status'] == 'mixing']
        for t in mixing:
            t['status'] = 'scoring'
        save()
        longest = max((probe(t['local'])['dur'] or 0) for t in mixing)
        audio, err = None, None
        try:
            if not self.make_music:
                raise RuntimeError('没有配置配乐生成')
            audio = self.make_music(prompt, longest)
            keep = Path(mixing[0]['local'])   # 配乐单独留一份：以后换掉某一段重拼时不用再买一首
            keep.with_name(keep.name.split('_')[0] + f'_music.{audio[1]}').write_bytes(audio[0])
        except Exception as e:
            err = str(e)[:200]
            self.log('配乐失败', err)
        for t in mixing:
            final = Path(t['local'])
            if audio:
                try:
                    tmp = final.with_name(final.stem + '_music.mp4')
                    t['beat'] = mix_music(final, audio[0], audio[1], tmp, t.get('cut_times'), voiced=has_voice(t))
                    tmp.replace(final); t['music'] = 'ok'; t['music_file'] = True
                except Exception as e:
                    t['warn'] = f'配乐合成出错，先给无声版：{str(e)[:120]}'
            else:
                t['music_missed'] = True; t['warn'] = f'配乐没生成成功，先给没配乐的版本（{err}）'
            self._publish(t, final)
        save()

    @staticmethod
    def _sum(t):
        segs = t.get('segs') or []
        costs = [s['usd_actual'] for s in segs if s.get('usd_actual') is not None]
        if costs:
            t['usd_actual'] = round(sum(float(c) for c in costs), 4)
        t['progress'] = f'{sum(1 for s in segs if s["status"] == "done")}/{len(segs)}'


def blob_publisher(blob, log=print):
    """取件员用：成片一律转存 R2 的 out/<任务号>/（长期保留）。原链接可公网访问时，转存失败退回原链接。"""
    def publish(t, local, src):
        try:
            url = blob.put(f'myvideo/out/{Path(local).name}', Path(local).read_bytes(), 'video/mp4', ttl_days=7)
            t['rehosted'] = True
            return url
        except Exception as e:
            if src and not is_internal(src):
                log('转存失败，先给原链接（会过期）', Path(local).name, type(e).__name__, str(e)[:120])
                return src
            raise
    return publish

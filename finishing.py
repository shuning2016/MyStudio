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
import subprocess, tempfile
from pathlib import Path

from pipeline import ffmpeg_bin, probe, _run

SCOPE = 2.39            # 宽银幕比例
SCOPE_MIN_SRC = 1.25    # 原片宽高比至少这么横才裁（4:3、16:9）；更窄的裁了会丢太多
GRADE = ("colortemperature=temperature=6300:mix=0.35,"
         "curves=master='0/0.03 0.25/0.235 0.5/0.5 0.75/0.77 1/0.98',"
         "vibrance=intensity=-0.06,eq=saturation=0.95:contrast=1.02")
LOOK = 'noise=alls=3:allf=t,vignette=angle=PI/9'
LONG_EDGE = 1920


def _band(path, w, h):
    """每 0.5 秒看一帧，按行算细节量，找每一时刻 2.39 构图带的位置，平滑后写成随时间变化的 y 表达式（像素）。
    返回 (表达式, 裁切高度)。"""
    W, H, FPS = 160, 120, 2
    raw = subprocess.run([ffmpeg_bin(), '-v', 'error', '-i', str(path), '-vf',
                          f'fps={FPS},scale={W}:{H},format=gray,edgedetect=low=0.08:high=0.2', '-f', 'rawvideo', '-'],
                         capture_output=True, timeout=600).stdout
    n = W * H; fr = [raw[i:i + n] for i in range(0, len(raw) - n + 1, n)]
    bh = round(H * (w / h) / SCOPE)   # 2.39 带占的行数（缩略图是 W×H，按原片比例换算）
    bh = max(1, min(H, bh))
    ys = []
    for k in range(len(fr)):
        win = fr[max(0, k - 1):k + 2]
        rows = [sum(sum(f[r * W:(r + 1) * W]) for f in win) for r in range(H)]
        top_v = max(rows) or 1
        busy = [r for r in range(H) if rows[r] > 0.12 * top_v] or [H // 2]
        hi_y = max(0, min(busy[0] - round(.05 * H), H - bh))            # 最上面的主体留住，上方再留一点空
        lo_y = max(0, min(busy[-1] + round(.04 * H) - bh, hi_y))         # 下面的主体也尽量留住；放不下时先保上面
        ys.append(max(range(lo_y, hi_y + 1), key=lambda y: sum(rows[y:y + bh])))
    if not ys:
        ys = [(H - bh) // 2]
    sm = [sum(ys[max(0, k - 2):k + 3]) / len(ys[max(0, k - 2):k + 3]) for k in range(len(ys))]   # 平滑：裁切框不能抖
    ch = int(h * bh / H) // 2 * 2
    pts = [(k / FPS + .25, y / H * h) for k, y in enumerate(sm)]
    expr = f'{pts[-1][1]:.1f}'
    for (t0, y0), (t1, y1) in reversed(list(zip(pts, pts[1:]))):
        expr = f'if(lt(t,{t1:.2f}),{y0:.1f}+({y1 - y0:.1f})*(t-{t0:.2f})/{t1 - t0:.2f},{expr})'
    expr = f'if(lt(t,{pts[0][0]:.2f}),{pts[0][1]:.1f},{expr})'
    return f'min({h - ch},max(0,{expr}))', ch


def finish(src, out, scope=False):
    """src → out（不能同名）。返回说明 dict(scope=是否裁了宽银幕, size='宽×高')。"""
    info = probe(src)
    w, h = info['w'], info['h']
    if not (w and h):
        raise ValueError('读不出视频尺寸')
    vf = []
    cut = scope and w / h >= SCOPE_MIN_SRC
    if cut:
        expr, ch = _band(src, w, h)
        vf.append(f"crop={w}:{ch}:0:{expr.replace(',', chr(92) + ',')}")
        h = ch
    long = max(w, h)
    if long < LONG_EDGE:   # 只放大不缩小（Veo 4K 保持原样）
        k = LONG_EDGE / long
        w, h = round(w * k / 2) * 2, round(h * k / 2) * 2
        vf.append(f'scale={w}:{h}:flags=lanczos,unsharp=5:5:0.35')
    else:
        w, h = w // 2 * 2, h // 2 * 2
        vf.append(f'scale={w}:{h}')
    vf += ['setsar=1', GRADE, LOOK, 'format=yuv420p']
    args = ['-v', 'error', '-y', '-i', str(src), '-vf', ','.join(vf), '-map', '0:v', '-map', '0:a?',
            '-c:v', 'libx264', '-preset', 'slow', '-crf', '19', '-maxrate', '16M', '-bufsize', '32M',
            '-c:a', 'copy', '-movflags', '+faststart', str(out)]
    _run(args, timeout=1800)
    return dict(scope=bool(cut), size=f'{w}×{h}')


def finish_inplace(path, scope=False, log=print):
    """就地做后期；出错就保留原片（成片已经付过钱，后期失败不能让它丢掉）。返回说明或 None。"""
    path = Path(path); tmp = path.with_name(path.stem + '_cine.mp4')
    try:
        r = finish(path, tmp, scope)
        if not probe(tmp)['dur']:
            raise RuntimeError('后期输出不是视频')
        tmp.replace(path)
        return r
    except Exception as e:
        log('电影化后期失败，发原片', path.name, str(e)[:160])
        tmp.unlink(missing_ok=True)
        return None

"""照片裁成视频画幅时不切掉人：按看图得到的人头位置决定裁哪里、选哪种比例。只算数，不碰图片，Vercel 和 Mac 共用。

2026-12-18 的教训：横图居中裁成竖版，爸爸被裁掉，而首尾帧是锁死的，提示词改了三轮都没用。
照片信息 p：{w, h, heads: [[左, 上, 右, 下], …], main: [左, 上, 右, 下]}，坐标是 0–1 的比例。
heads 是每个人（或画中主角）的头，绝不能切；main 是主体连同手里的东西，尽量留住。旧任务没有这些，就照旧居中裁。
"""
CANDIDATES = {'9:16': 9 / 16, '3:4': 3 / 4, '1:1': 1.0, '4:3': 4 / 3, '16:9': 16 / 9}
MARGIN = .04      # 头边上多留一点：不贴着画框，也补上看图给的框常常短一截下巴
CUT = .04         # 头被切掉超过这么多才算“切到人”（看图给的位置本来就有几个百分点误差）


def box(v):
    """看图模型给的 0–1000 坐标 → 0–1；不合理就返回 None。"""
    if isinstance(v, (list, tuple)) and len(v) == 1:   # 模型偶尔多包一层括号
        v = v[0]
    try:
        x0, y0, x1, y1 = (min(1.0, max(0.0, float(x) / 1000)) for x in v)
    except (TypeError, ValueError):
        return None
    return [round(x, 4) for x in (x0, y0, x1, y1)] if x1 - x0 > .005 and y1 - y0 > .005 else None


def clean(ph, size=None):
    """把看图结果里的位置整理好，就地改 ph。"""
    if 'heads' in ph:
        ph['heads'] = [b for b in (box(x) for x in (ph.get('heads') or [])[:40]) if b]
    if 'main' in ph:
        ph['main'] = box(ph.get('main'))
    if size:
        ph['w'], ph['h'] = size
    return ph


def known(p):
    return bool(p and p.get('w') and p.get('h') and 'heads' in p)


def window(p, ratio):
    """裁哪一块：返回 (左, 上, 右, 下) 比例坐标。先保证头都在，再尽量留住主体，其余居中。"""
    src = p['w'] / p['h']
    if abs(src / ratio - 1) < .01:
        return 0.0, 0.0, 1.0, 1.0
    ax = 0 if src > ratio else 1                       # 0 = 裁左右，1 = 裁上下
    size = ratio / src if ax == 0 else src / ratio
    span = lambda bs: (min(b[ax] for b in bs), max(b[ax + 2] for b in bs)) if bs else None
    heads, main = span(p.get('heads') or []), span([p['main']] if p.get('main') else [])
    start = .5 - size / 2
    for s, pad in ((main, 0), (heads, MARGIN)):        # 后一条优先级更高，所以放后面
        if not s:
            continue
        a, b = s[0] - pad, s[1] + pad
        start = min(max(start, b - size), a) if b - a <= size else (a + b - size) / 2
    start = min(max(0.0, start), 1 - size)
    return (start, 0.0, start + size, 1.0) if ax == 0 else (0.0, start, 1.0, start + size)


def _seen(b, w):
    iw = max(0, min(b[2], w[2]) - max(b[0], w[0])); ih = max(0, min(b[3], w[3]) - max(b[1], w[1]))
    return iw * ih / ((b[2] - b[0]) * (b[3] - b[1]))


def loss(p, ratio):
    """裁成这个比例会损失什么：{cut: 切到几个人, head: 最惨的头少了多少, main: 主体少了多少, area: 画面少了多少}。"""
    if not known(p):
        return dict(cut=0, head=0.0, main=0.0, area=0.0)
    w = window(p, ratio); heads = [1 - _seen(b, w) for b in p.get('heads') or []]
    return dict(cut=sum(x > CUT for x in heads), head=round(max(heads or [0]), 3), main=round(1 - _seen(p['main'], w), 3) if p.get('main') else 0.0,
                area=round(1 - (w[2] - w[0]) * (w[3] - w[1]), 3))


def choose(photos, allowed=None):
    """给几张照片选一个共同的比例：先看切不切人，再看主体和画面损失。返回 (比例, 说明) 或 (None, '')。"""
    ps = [p for p in photos or [] if known(p)]
    if not ps or len(ps) != len(photos or []):
        return None, ''
    def cost(k):
        ls = [loss(p, CANDIDATES[k]) for p in ps]
        return (sum(x['cut'] for x in ls), round(max(x['head'] for x in ls) if any(x['cut'] for x in ls) else 0, 2),
                round(sum(x['main'] for x in ls) + sum(x['area'] for x in ls) * .5, 3), abs(CANDIDATES[k] - ps[0]['w'] / ps[0]['h']))
    k = min(allowed or CANDIDATES, key=cost)
    first = min(CANDIDATES, key=lambda x: abs(CANDIDATES[x] - ps[0]['w'] / ps[0]['h']))
    bad = cuts(photos, first)
    return k, (f'画面自动用 {k}：用 {first} 会切掉{bad}' if bad and k != first and not cuts(photos, k) else '')


def cuts(photos, ratio):
    """用这个比例会切到人的照片，给人看的说明；不会就返回空。ratio 是比例名。"""
    v = CANDIDATES.get(ratio) or (21 / 9 if ratio == '21:9' else None)
    if not v:
        return ''
    return '、'.join(f'照片 {i + 1} 里的 {x["cut"]} 个人' for i, x in enumerate(loss(p, v) for p in photos or []) if x['cut'])

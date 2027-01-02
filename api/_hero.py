"""照片里没有的主角（2027-01-02）：先画一张定妆图给用户确认，再把它画进每段开头 / 结尾用的照片里，然后才生成视频。
Vercel 和 Mac 共用：这里只算「还差什么」、改记录、排队（status=draw_queued）；画图由 Mac 的 heroes.py 做。

为什么：双头鸟只写在想法里，四张照片都没有它。视频模型每段只看得到开头那张图，只能照文字各画各的：
有的段一个头、有的段两个头，每段长得都不一样；改文字重做了一遍还是这样，Muse 一周的额度就用完了。

存在分镜里：sb['hero'] = {
  list:   [{name, look, v: [{local, url, usd, at, note}], pick, ok}]     定妆图，ok = 用户说就用这个样子
  frames: {'0': {v: [{local, url, usd, at, note, problems, box}], pick} 或 {skip: 为什么这张里不画}}   照片下标 → 画进主角之后的图
  off:    用户说不用画，照文字拍
  want:   {op: 'sheet', i, note} 或 {op: 'frames', only: [照片下标], note}   交给 Mac 做的事，做完清掉
  error:  上次没画成的原因 }
"""
import re
from _framing import known

IMG_USD = 0.08      # Nano Banana 3 一张 2K 图，带参考图（2026-12-31 账单 $0.069–0.079）
MAX_HEROES = 3
MAX_VERSIONS = 8


def clean_list(raw, old=()):
    """AI 认出来的主角 → 记录。名字和以前一样的，留着画好、确认过的定妆图。"""
    keep = {h['name']: h for h in old or []}; out = []
    for x in raw if isinstance(raw, list) else []:
        if not isinstance(x, dict):
            continue
        name = re.sub(r'\s+', ' ', str(x.get('name') or '')).strip()[:20]; look = str(x.get('look') or '').strip()[:300]
        if name and look and name not in [h['name'] for h in out]:
            out.append(keep.get(name) or dict(name=name, look=look, v=[], pick=None, ok=False))
    return out[:MAX_HEROES]


def cur(x):
    """现在用的那一版；没有就返回 None。"""
    v, k = (x or {}).get('v') or [], (x or {}).get('pick')
    return v[k] if isinstance(k, int) and 0 <= k < len(v) else None


def used_photos(plan):
    """会真的发给视频模型的照片：每段的开头、结尾。"""
    return sorted({k for x in plan for s in x['segs'] for k in (s.get('first'), s.get('last')) if isinstance(k, int) and not isinstance(k, bool)})


def active(sb):
    h = (sb or {}).get('hero') or {}
    return h if h.get('list') and not h.get('off') else None


def state(sb, plan):
    """{stage, missing, need, usd}。stage：none 不需要 / off 用户不要 / sheet 定妆图还没画或没确认 / frames 还有照片没画进去 / ready。
    没有照片时只用定妆图当长相说明，不画进照片。"""
    h = (sb or {}).get('hero') or {}
    if not h.get('list'):
        return dict(stage='none')
    if h.get('off'):
        return dict(stage='off')
    need = used_photos(plan); fr = h.get('frames') or {}
    missing = [k for k in need if not (fr.get(str(k)) or {}).get('skip') and not cur(fr.get(str(k)))]
    stage = 'sheet' if not all(x.get('ok') and cur(x) for x in h['list']) else 'frames' if missing else 'ready'
    return dict(stage=stage, need=need, missing=missing, usd=round(IMG_USD * len(missing), 2), each=IMG_USD)


def names(sb):
    return '、'.join(x['name'] for x in ((sb or {}).get('hero') or {}).get('list') or [])


def block_reason(sb, plan):
    """还不能生成视频的原因；可以生成返回 ''。页面和服务器都用它，防止绕过去。"""
    st = state(sb, plan)['stage']
    if st == 'sheet':
        return f'照片里没有「{names(sb)}」：先画一张定妆图、确认长什么样，再生成视频（或者选「不用画，照文字拍」）'
    if st == 'frames':
        return f'「{names(sb)}」还没画进每段的开头图，先画好再生成视频'
    return ''


def request(sb, plan, req):
    """页面上的一次操作，就地改 sb。返回 True = 要交给 Mac 画，False = 只改记录。"""
    h = sb.get('hero') or {}
    if not h.get('list'):
        raise ValueError('这份分镜没有要画定妆图的主角')
    act = req.get('act'); note = str(req.get('note') or '').strip()[:300]; h.pop('error', None)

    def hero():
        i = req.get('i')
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(h['list']):
            raise ValueError('找不到这个主角')
        return i, h['list'][i]
    if act == 'off':
        h['off'] = bool(req.get('off')); return False
    if act == 'sheet':      # 画 / 重画定妆图；look 是用户改过的长相
        i, x = hero()
        if len(x['v']) >= MAX_VERSIONS:
            raise ValueError(f'这个主角已经画了 {MAX_VERSIONS} 版，到上限了')
        if str(req.get('look') or '').strip():
            x['look'] = str(req['look']).strip()[:300]
        x['ok'] = False; h['frames'] = {}; h['off'] = False; h['want'] = dict(op='sheet', i=i, note=note); return True
    if act == 'pick':       # 换回以前画的一版
        i, x = hero(); v = req.get('v')
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < len(x['v']):
            raise ValueError('找不到这一版')
        if v != x['pick']:
            x.update(pick=v, ok=False); h['frames'] = {}
        return False
    if act == 'ok':         # 就用这个样子；全部确认后接着画进照片
        i, x = hero()
        if not cur(x):
            raise ValueError('定妆图还没画')
        x['ok'] = True; st = state(sb, plan)
        if st['stage'] != 'frames':
            return False
        h['want'] = dict(op='frames', only=st['missing'], note=''); return True
    if act == 'frames':     # 补画缺的（换了模型、换了时长后多用到的照片）
        st = state(sb, plan)
        if st['stage'] != 'frames':
            raise ValueError('没有要补画的')
        h['want'] = dict(op='frames', only=st['missing'], note=''); return True
    if act in ('frame', 'frame_pick'):
        k = req.get('k'); f = (h.get('frames') or {}).get(str(k))
        if not isinstance(k, int) or isinstance(k, bool) or k not in used_photos(plan) or not f or state(sb, plan)['stage'] == 'sheet':
            raise ValueError('找不到这张图')
        if act == 'frame_pick':
            v = req.get('v')
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < len(f.get('v') or []):
                raise ValueError('找不到这一版')
            f['pick'] = v; return False
        if len(f.get('v') or []) >= MAX_VERSIONS:
            raise ValueError(f'这张已经画了 {MAX_VERSIONS} 版，到上限了')
        h['want'] = dict(op='frames', only=[k], note=note); return True
    raise ValueError('不支持的操作')


def photos_of(sb):
    """看图结果 + 主角：说明里写上它已经在画面里；它的头算进「不能裁掉」的头里。没有主角时原样返回。"""
    ps = (sb or {}).get('photos') or []; h = active(sb)
    if not h:
        return ps
    out = []
    for i, p in enumerate(ps):
        v = cur((h.get('frames') or {}).get(str(i)))
        if v:
            p = dict(p, characters=True, caption=f'{p.get("caption") or ""}（{names(sb)}已经画在这张图里，样子以图为准）')
            if v.get('box') and known(p):
                p['heads'] = list(p.get('heads') or []) + [v['box']]
        out.append(p)
    return out

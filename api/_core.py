"""MyAIS Studio 公共逻辑：工具能力、单价、参数映射与预估。
本机服务器（server.py）和 Vercel 在线预览（api/*.py）共用这一份，保证预估一致。
不含任何密钥。
"""

# 支持的视频工具（2026-12-17 选定：Seedance / 可灵 / Veo，各用最好的型号）
TOOLS = {
    'seedance': dict(name='Seedance 2.5', model='dreamina-seedance-2-5-260628',
                     res=['720p', '1080p', '4k'], dur=(4, 30), ratios='all',
                     note='1 张=首帧 · 2 张=首尾帧 · 3 张以上=参考图（最多 9 张）'),
    'kling': dict(name='可灵 V4', model='kling-v4-tokenhub',
                  res=None, dur=(3, 15), ratios='crop',
                  note='1 张=首帧 · 2 张以上=首张+末张作首尾帧；分辨率由模型决定（实测 1660×1244）'),
    'veo': dict(name='Veo 3.1', model='veo-3.1-generate-001',
                res=['720p', '1080p', '4k'], dur=(4, 8), ratios=['16:9', '9:16'],
                note='最长 8 秒，只有 16:9 / 9:16；1 张=首帧 · 2 张以上=首尾帧'),
}
RATIO_VAL = {'adaptive': None, '9:16': 9 / 16, '3:4': 3 / 4, '1:1': 1, '4:3': 4 / 3, '16:9': 16 / 9, '21:9': 21 / 9}
MAX_JOB_USD_DEFAULT = 30.0


def per_second_usd(tool, res):
    """按 2026-12-17 实际账单反推的单价（美元/秒）。"""
    if tool == 'seedance':   # token = 宽×高×24×秒/1024，约 $11.7 / 百万 token
        mp = {'720p': 0.93, '1080p': 2.08, '4k': 8.29}[res]
        return mp * 1e6 * 24 / 1024 * 11.7e-6
    if tool == 'kling':
        return 0.19
    if tool == 'veo':
        return 0.60 if res == '4k' else 0.40   # 4k 实测；720p/1080p 按公开价
    raise ValueError(tool)


def plan(req):
    """把统一设置映射成每个工具的实际参数，附调整说明和预估费用。"""
    n_img = len(req.get('images') or []) or int(req.get('image_count', 0) or 0)
    count = max(1, min(4, int(req.get('count', 1))))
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
        want = int(req['duration'])
        lo, hi = cap['dur']
        dur = max(lo, min(hi, want))
        if t == 'veo':
            dur = min([4, 6, 8], key=lambda x: (abs(x - dur), -x))
        if dur != want:
            notes.append(f'时长 {want}s → {dur}s（支持 {lo}–{hi}s）')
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
        if n_img > 2 and t in ('kling', 'veo'):
            notes.append(f'只用第 1 张和第 {n_img} 张作首尾帧，中间 {n_img - 2} 张不参与')
        if n_img > 9 and t == 'seedance':
            notes.append('Seedance 只用前 9 张参考图')
        if n_img and t == 'seedance':
            notes.append('Seedance 会拒绝有清晰真人的照片（不扣费），有人物的照片建议用可灵/Veo')
        usd = round(per_second_usd(t, res if t != 'kling' else '1080p') * dur, 2)
        out.append(dict(tool=t, name=cap['name'], resolution=res_eff, duration=dur, ratio=ratio_eff,
                        notes=notes, usd_each=usd, count=count, usd=round(usd * count, 2)))
    return out


def estimate(req, max_usd=MAX_JOB_USD_DEFAULT):
    p = plan(req)
    return {'plan': p, 'total': round(sum(x['usd'] for x in p), 2), 'max': max_usd}

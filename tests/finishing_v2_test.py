"""后期第二版：台词按 line_at 出现、台词超长如实提示、动画剪段尾停住的帧且每个接缝都记切点、切点对不上不丢字幕、
片头片名不压第 1 镜、无损中间文件、一拍二默认关、环境声听得见、音效让开台词。本机 ffmpeg 现场做小视频，不调付费接口。
运行：python3 tests/finishing_v2_test.py"""
import base64, inspect, math, os, re, subprocess, sys, tempfile
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), 'api'), HERE]
import pipeline, finishing, sound                                     # noqa: E402
from pipeline import ffmpeg_bin, probe, stitch, seam_plan              # noqa: E402
from fakes import Resp, wav                                           # noqa: E402

ok = True
def check(name, cond, info=''):
    global ok
    ok &= bool(cond); print(('✓ ' if cond else '✗ ') + name + ('' if cond else f'  ←  {info}'))

def run(*a):
    subprocess.run([ffmpeg_bin(), '-hide_banner', '-v', 'error', '-y', *map(str, a)], check=True)

def pcm(sec):
    return b''.join(int(8000 * math.sin(i / 10)).to_bytes(2, 'little', signed=True) for i in range(int(24000 * sec)))

LEN = {'你好呀': 1.0, '嗨': .8, '出发': .7, '长长长': 3.0, '好': .6}
calls = []
def post(url, headers=None, json=None, timeout=None):
    text = json['contents'][0]['parts'][0]['text'].split('LINE: ')[-1]
    calls.append(text)
    return Resp(200, {'candidates': [{'content': {'parts': [{'inlineData': {'data': base64.b64encode(pcm(LEN.get(text, 1.0))).decode()}}]}}], 'usageMetadata': {'priceCostUsd': 0}})

def ass_times(text, style='S'):
    sec = lambda s: int(s.split(':')[0]) * 3600 + int(s.split(':')[1]) * 60 + float(s.split(':')[2])
    return [(sec(a), sec(b), t) for a, b, st, t in re.findall(r'Dialogue: \d+,([\d:.]+),([\d:.]+),(\w+),,0,0,0,,(.*)', text) if st == style]

td = Path(tempfile.mkdtemp())

# ======================= ① 台词时刻按 line_at / ⑧ 音效让开台词 / ② 台词超长 =======================
SB = dict(cast=[dict(name='甲', voice='boy'), dict(name='乙', voice='girl_small')], shots=[
    dict(sec=4, who=['甲'], line='甲：你好呀', line_at=2.0, sfx=[]),
    dict(sec=4, who=['乙'], line='乙：嗨', sfx=[dict(name='啵', at=.5)]),
    dict(sec=5, who=['甲', '乙'], line='全家：出发', line_at=1.0, sfx=[]),
    dict(sec=2, who=['甲'], line='甲：长长长', sfx=[]),
    dict(sec=4, who=['乙'], line='乙：好', line_at=.2, sfx=[]),
])
S = sound.Sound('https://compass.test', 'tok', post=post, retry_s=0, log=lambda *a: None)
cues, errs = S.cues(SB, td / 'snd')
v = [q['voice'] for q in cues]
check('有 line_at：台词从 line_at 开始说', abs(v[0][0]['at'] - 2.0) < .01, v[0])
check('没有 line_at：回退到 LEAD', abs(v[1][0]['at'] - sound.LEAD) < .01, v[1])
check('音效落在说话区间里：挪到说完之后', cues[1]['sfx'] and cues[1]['sfx'][0]['at'] >= v[1][0]['at'] + v[1][0]['dur'] - .01, (cues[1]['sfx'], v[1]))
check('同一镜两人：按 line_at 和顺序排开，不再挤在一起', len(v[2]) == 2 and abs(v[2][0]['at'] - 1.0) < .01 and v[2][1]['at'] >= v[2][0]['at'] + v[2][0]['dur'] - .01, v[2])
long = v[3][0]
check('台词超长：最多加速 1.15 倍', long['dur'] >= 3.0 / 1.15 - .08, long)
check('台词超长：如实写会延续到下一镜（第 4 镜、多出的秒数）', any('第 4 镜台词比镜头长' in e and '会延续到下一镜' in e for e in errs), errs)
check('不再说「会被切掉」', not any('切掉' in e for e in errs), errs)
spill = long['at'] + long['dur'] - 2
check('下一镜的台词等上一句说完再开始', v[4][0]['at'] >= spill + .05, (v[4], spill))

edges = [0.0, 4, 8, 13, 15, 19]
ass = finishing.subtitles([s['line'] for s in SB['shots']], edges, 1920, 1080, cues)
st = ass_times(ass)
check('每镜一句字幕', len(st) == 5, st)
check('字幕跟着 line_at 出现（第 1 镜约 2 秒处）', abs(st[0][0] - (2.0 - .08)) < .05, st[0])
check('超长台词的字幕显示到声音结束（跨过切点）', st[3][1] >= 13 + long['at'] + long['dur'] - .05 and st[3][1] > 15, (st[3], long))
check('字幕之间不重叠', all(a[1] <= b[0] + 1e-6 for a, b in zip(st, st[1:])), st)

# ======================= ③ 动画拼接：剪段尾停住的帧、硬切、每个接缝都有切点 =======================
def clip(path, vf, seconds=2, audio=True, size='320x240'):
    a = ['-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=24:duration={seconds}']
    if audio:
        a += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={seconds + 1}']
    a += ['-vf', vf, '-c:v', 'libx264', '-pix_fmt', 'yuv420p'] + (['-c:a', 'aac', '-shortest'] if audio else ['-an'])
    run(*a, path); return path

a = clip(td / 'a.mp4', 'tpad=stop_mode=clone:stop_duration=0.4')
b = clip(td / 'b.mp4', 'hue=h=90')
c = clip(td / 'c.mp4', 'tpad=stop_mode=clone:stop_duration=0.4,hue=h=180')
plan = seam_plan([a, b, c], 24)
ct = []; out = stitch([a, b, c], td / 'anime.mp4', cuts=[False, False], times=ct, smooth='trim')
d = probe(out)['dur']; tail = plan[0]['tail'] / 24
check('动画：段尾停住的帧被剪掉（硬切，不溶接）', abs(d - (2.4 + 2 + 2.4 - tail)) < .1 and tail > .25, (d, plan))
check('动画：每个接缝都记切点（不只真换镜头的）', len(ct) == 2 and abs(ct[0] - (2.4 - tail)) < .06 and abs(ct[1] - (ct[0] + 2)) < .06, ct)
ctp = []; stitch([b, b], td / 'plainall.mp4', cuts=[False], times=ctp, smooth=False, every=True)
check('直接拼也能要求每个接缝都记切点', len(ctp) == 1 and abs(ctp[0] - 2) < .06, ctp)
check('照片版拼接不变：连着的接缝不算切点', (lambda t: (stitch([b, b], td / 'ph.mp4', cuts=[False], times=t), t)[1])([]) == [])
src = (Path(HERE).parent / 'pipeline.py').read_text(encoding='utf-8') + (Path(HERE).parent / 'segredo.py').read_text(encoding='utf-8') + (Path(HERE).parent / 'hires.py').read_text(encoding='utf-8')
check('成片、换段重拼、高清版重拼：动画都走「只剪段尾」', src.count("smooth='trim' if t.get('anime') else True") == 3, src.count("smooth='trim'"))

# 切点数对不上：按段长推算，不丢字幕和配音
four = td / 'four.mp4'; run('-f', 'lavfi', '-i', 'color=c=0x8090A0:s=640x360:d=4:r=24', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', 4, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', four)
vq = [dict(voice=[dict(f=v[0][0]['f'], at=.3, dur=1.0, text='你好呀')], sfx=[]), dict(voice=[dict(f=v[1][0]['f'], at=.3, dur=.8, text='嗨')], sfx=[])]
r = finishing.finish_plain(four, td / 'four_o.mp4', [], dict(subs=['甲：你好呀', '乙：嗨'], cues=vq, segs=[dict(duration=2), dict(duration=2)]))
check('切点数对不上：按段长推算切点，字幕、配音都在', r['subs'] and r['voiced'] and r.get('guessed_cuts'), r)
r = finishing.finish_plain(four, td / 'four_o2.mp4', [], dict(subs=['甲：你好呀', '乙：嗨', '甲：好']))
check('连段长都没有：平均分，也不丢字幕', r['subs'] and r.get('guessed_cuts'), r)

# ======================= ⑤ 片名不压第 1 镜 =======================
H = 360
ass = finishing.subtitles(['', ''], [0, 3, 6], 640, H, None, '海边的冰激凌')
sty = re.search(r'Style: T,[^,]+,(\d+),(?:[^,]*,){15}(\d+),', ass)
check('片名：下三分之一小字，字高 ≤ 7%', sty and int(sty.group(1)) <= .07 * H and sty.group(2) in ('1', '2', '3'), sty and sty.groups())
mv = td / 'mv.mp4'; run('-f', 'lavfi', '-i', 'color=c=0x6080A0:s=640x360:d=6:r=24', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', mv)
finishing.finish_plain(mv, td / 't1.mp4', [3], dict(title='海边的冰激凌')); finishing.finish_plain(mv, td / 't0.mp4', [3], {})
def region(f, t, y0, y1):
    raw = subprocess.run([ffmpeg_bin(), '-v', 'error', '-ss', str(t), '-i', str(f), '-frames:v', '1', '-vf', f'scale=96:54,format=gray,crop=96:{y1 - y0}:0:{y0}', '-f', 'rawvideo', '-'], capture_output=True).stdout
    return list(raw)
top1, top0 = region(td / 't1.mp4', 1.5, 0, 34), region(td / 't0.mp4', 1.5, 0, 34)
low1, low0 = region(td / 't1.mp4', 1.5, 34, 54), region(td / 't0.mp4', 1.5, 34, 54)
check('片名出来时：画面上面三分之二一点没动', max(abs(x - y) for x, y in zip(top1, top0)) <= 3)
check('片名确实打在下三分之一', max(abs(x - y) for x, y in zip(low1, low0)) > 40)
check('总时长不变', abs(probe(td / 't1.mp4')['dur'] - 6) < .1)

# ======================= ④ 无损中间文件、只在最后有损一次、720p 放大加锐化 =======================
prof = lambda f: re.search(r'Video: h264 \(([^)]*)\)', subprocess.run([ffmpeg_bin(), '-hide_banner', '-i', str(f)], capture_output=True, text=True).stderr).group(1)
ll = stitch([a, b], td / 'll.mp4', smooth='trim', lossless=True, times=[])
check('要做后期的拼接：中间文件无损（High 4:4:4 Predictive, qp 0）', '4:4:4' in prof(ll), prof(ll))
check('不做后期的拼接：照常可播放的 H.264', '4:4:4' not in prof(stitch([a, b], td / 'nl.mp4', smooth='trim', times=[])))
r = finishing.finish_plain(ll, td / 'll_o.mp4', [], dict(segs=[dict(duration=2), dict(duration=2)]))
check('后期最后一次有损编码：手机能放', '4:4:4' not in prof(td / 'll_o.mp4'), prof(td / 'll_o.mp4'))
hd = clip(td / 'hd.mp4', 'null', 1, audio=False, size='1280x720')
r = finishing.finish_plain(hd, td / 'hd_o.mp4', [], {})
check('720p 动画放大到 1080p 并适度锐化', r['size'] == '1920×1080' and r.get('sharp'), r)
check('1080p 原片不再锐化', not finishing.finish_plain(td / 'hd_o.mp4', td / 'hd_o2.mp4', [], {}).get('sharp'))
keep_fp = finishing.finish_plain
def boom(*a, **k): raise RuntimeError('x')
finishing.finish_plain = boom; lf = td / 'll_fail.mp4'; lf.write_bytes(ll.read_bytes())
got = finishing.finish_inplace(lf, False, log=lambda *a: None, task=dict(anime=True)); finishing.finish_plain = keep_fp
check('后期失败也不发无损文件：转成手机能放的', got is None and '4:4:4' not in prof(lf) and abs(probe(lf)['dur'] - probe(ll)['dur']) < .1, prof(lf))
pf = inspect.getsource(pipeline.Pipeline._finish)
check('成片拼接只在要做后期时用无损', 'lossless=bool(self.cine)' in pf)

# ======================= ⑥ 一拍二默认关 =======================
import _anime                                                         # noqa: E402
params = dict(storyboard=dict(title='t', shots=[dict(line='', action='a', fade=False)]), ratio='16:9')
q = dict(tool='muse', name='Muse', resolution='720p', duration=4, secs=[4], video_usd=1)
check('一拍二默认关', _anime._tasks(params, q, True)[0]['twos'] is False)
check('页面上一拍二默认不勾', 'twos:false' in (Path(HERE).parent / 'anime.html').read_text(encoding='utf-8'))

# ======================= ⑦ 环境声听得见、说话只让 6 dB、不忽大忽小 =======================
check('说话时音乐只让开约 6 dB', abs(sound.DUCK_DB + 6) < .01, sound.DUCK_DB)
check('配乐、环境声不再用单遍 loudnorm（短片会忽大忽小）', 'loudnorm=' not in inspect.getsource(pipeline.mix_music))
amb = td / 'amb.mp4'; run('-f', 'lavfi', '-i', 'color=s=320x240:d=8:r=24', '-f', 'lavfi', '-i', 'anoisesrc=d=8:c=pink:a=0.05', '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', amb)
sil = td / 'sil.mp4'; run('-f', 'lavfi', '-i', 'color=s=320x240:d=8:r=24', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', 8, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', sil)
mus = wav(8)
pipeline.mix_music(amb, mus, 'wav', td / 'amb_m.mp4'); pipeline.mix_music(sil, mus, 'wav', td / 'sil_m.mp4')
lt, lm = sound.lufs(td / 'amb_m.mp4'), sound.lufs(td / 'sil_m.mp4')
la = 10 * math.log10(max(1e-9, 10 ** (lt / 10) - 10 ** (lm / 10)))
check('配乐约 -16 LUFS', abs(lm + 16) < 1.5, lm)
check('模型自带的环境声约 -24 LUFS（以前 -30，几乎听不见）', abs(la + 24) < 2.5, f'环境声 {la:.1f} / 整体 {lt:.1f} / 音乐 {lm:.1f}')
step = td / 'step.wav'; run('-f', 'lavfi', '-i', "aevalsrc=exprs='if(lt(t,4),0.03,0.3)*sin(2*PI*330*t)':s=48000:d=8", step)
pipeline.mix_music(sil, step.read_bytes(), 'wav', td / 'step_m.mp4')
part = lambda f, s, e: (run('-ss', s, '-t', e - s, '-i', f, td / f'p{s}.wav'), sound.lufs(td / f'p{s}.wav'))[1]
q1, q2 = part(td / 'step_m.mp4', 1, 3.5), part(td / 'step_m.mp4', 4.5, 6)
check('配乐用线性增益：原来的轻重对比保住（不被动态 loudnorm 抹平）', q2 - q1 > 15, (q1, q2))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

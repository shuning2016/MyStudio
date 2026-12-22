"""电影化后期（finishing.py）+ 环境声垫底（pipeline.mix_music）+ 电影摄影 skill 接进提示词。本机 ffmpeg 现场做小视频，不花钱。
运行：python3 tests/cinema_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import os, sys, subprocess, tempfile
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _core, skillbook, finishing                          # noqa: E402
from pipeline import ffmpeg_bin, probe, mix_music, keeps_sound  # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, '' if cond else extra)

td = Path(tempfile.mkdtemp())
def clip(name, size, audio=True, d=3):
    f = td / name
    a = ['-f', 'lavfi', '-i', f'sine=f=300:d={d}'] if audio else []
    # 上方一个白色“山顶”、下方一条“船”，中间空：构图带要把两者都框住
    w, h = map(int, size.split('x'))
    vf = (f"drawbox=x={w//3}:y={h//5}:w={w//4}:h={h//14}:color=white:t=fill,"
          f"drawbox=x={w//8}:y={h*3//5}:w={w//6}:h={h//16}:color=white:t=fill")
    subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=0x3060a0:s={size}:d={d}:r=24', *a,
                    '-vf', vf, '-pix_fmt', 'yuv420p', *(['-shortest'] if audio else []), str(f)], check=True)
    return f

# 1 后期
r = finishing.finish(clip('l.mp4', '960x720'), td / 'l_o.mp4', scope=True); i = probe(td / 'l_o.mp4')
check('横版 + 自适应：裁成 2.39 宽银幕、放大到 1920 宽、声音保留', r['scope'] and i['w'] == 1920 and abs(i['w'] / i['h'] - 2.39) < .02 and i['audio'], (r, i))
check('时长不变', abs(i['dur'] - 3) < .1, i['dur'])
r = finishing.finish(clip('n.mp4', '960x720'), td / 'n_o.mp4', scope=False); i = probe(td / 'n_o.mp4')
check('自己指定了比例：不裁，只调色放大', not r['scope'] and (i['w'], i['h']) == (1920, 1440), i)
r = finishing.finish(clip('p.mp4', '720x1280', audio=False), td / 'p_o.mp4', scope=True); i = probe(td / 'p_o.mp4')
check('竖版：不裁宽银幕，长边放大到 1920', not r['scope'] and (i['w'], i['h']) == (1080, 1920) and not i['audio'], i)
big = clip('b.mp4', '2560x1440', audio=False, d=1); finishing.finish(big, td / 'b_o.mp4', scope=False)
check('比 1920 大的不缩小', probe(td / 'b_o.mp4')['w'] == 2560)
# 裁切框把“山顶”和“船”都留住：输出画面里上下两块白都在
f = td / 'frame.png'; subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-ss', '1.5', '-i', str(td / 'l_o.mp4'), '-frames:v', '1', '-vf', 'scale=96:-2,format=gray', '-f', 'rawvideo', str(f)], check=True)
px = f.read_bytes(); W = 96; H = len(px) // W; rows = [max(px[y * W:(y + 1) * W]) for y in range(H)]
bright = [y for y in range(H) if rows[y] > 200]
check('宽银幕构图带同时框住上面的山顶和下面的船', bright and bright[0] > 0 and bright[-1] < H - 1 and len({y // max(1, H // 4) for y in bright}) >= 2, (bright, H))
bad = td / 'bad.mp4'; bad.write_bytes(b'not a video'); keep = bad.read_bytes()
check('后期失败：返回 None，原文件不动', finishing.finish_inplace(bad, True, log=lambda *a: None) is None and bad.read_bytes() == keep)

# 1b 按切点分镜头：拼接时记下切点；每个镜头自己的构图带、颜色对齐
from pipeline import stitch
x1, x2 = clip('c1.mp4', '960x720', d=2), td / 'c2.mp4'
subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x806040:s=960x720:d=2:r=24', '-f', 'lavfi', '-i', 'sine=d=2',
                '-vf', 'drawbox=x=300:y=500:w=200:h=60:color=white:t=fill', '-shortest', '-pix_fmt', 'yuv420p', str(x2)], check=True)
ct = []; stitch([x1, x2], td / 'cc.mp4', cuts=[True], times=ct)
check('拼接时记下硬切的时刻', len(ct) == 1 and 1.3 < ct[0] < 2.1, ct)
ct2 = []; stitch([x1, x1], td / 'cc2.mp4', cuts=[False], times=ct2); check('连着的接缝不算切点', ct2 == [])
r = finishing.finish(td / 'cc.mp4', td / 'cc_o.mp4', True, ct); check('按切点分成 2 个镜头分别处理', r['shots'] == 2 and abs(probe(td / 'cc_o.mp4')['dur'] - probe(td / 'cc.mp4')['dur']) < .1, r)
c1, c2 = finishing._colour(td / 'cc.mp4', 0, ct[0]), finishing._colour(td / 'cc.mp4', ct[0], probe(td / 'cc.mp4')['dur'])
o1, o2 = finishing._colour(td / 'cc_o.mp4', 0, ct[0]), finishing._colour(td / 'cc_o.mp4', ct[0], probe(td / 'cc_o.mp4')['dur'])
check('两个镜头的颜色差距变小', abs(o1[2] - o2[2]) < abs(c1[2] - c2[2]), (c1, c2, o1, o2))
# 淡淡的山顶（细节只有最大值的几个百分点）也要留住
f = td / 'faint.mp4'
subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x80b0e0:s=960x720:d=2:r=24', '-f', 'lavfi', '-i', 'testsrc2=s=960x300:d=2:r=24',
                '-filter_complex', '[0]drawbox=x=460:y=160:w=40:h=12:color=white:t=fill[a];[a][1]overlay=0:420', '-pix_fmt', 'yuv420p', str(f)], check=True)
pts, ch = finishing._band(f, 0, 2, 960, 720)
check('淡的山顶也框进去（构图带上沿在山顶之上）', all(y <= 160 for _, y in pts), [round(y) for _, y in pts])

# 2 环境声垫在配乐下面
music = td / 'm.wav'; subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=600:d=2', str(music)], check=True)
mix_music(clip('a.mp4', '320x240'), music.read_bytes(), 'wav', td / 'mix.mp4'); i = probe(td / 'mix.mp4')
check('有环境声的成片：配乐 + 环境声，时长跟视频', i['audio'] and abs(i['dur'] - 3) < .15, i)
mix_music(clip('s.mp4', '320x240', audio=False), music.read_bytes(), 'wav', td / 'mix2.mp4')
check('无声成片照旧只配乐', probe(td / 'mix2.mp4')['audio'])
check('留不留模型的声音', keeps_sound(dict(tool='muse', want_music=True)) and not keeps_sound(dict(tool='muse', want_music=False, audio=False))
      and not keeps_sound(dict(tool='kling', want_music=True, audio=False)) and keeps_sound(dict(tool='veo', audio=True)))

# 3 新任务带上“要不要宽银幕”
p = _core.plan(dict(tools=['kling'], image_count=1, resolution='480p', duration=5, ratio='adaptive'))
q = _core.plan(dict(tools=['kling'], image_count=1, resolution='480p', duration=5, ratio='16:9'))
check('自适应 → 宽银幕；指定比例 → 不裁', _core.make_tasks(p)[0]['scope'] is True and _core.make_tasks(q)[0]['scope'] is False)

# 4 摄影 skill 和提示词检查
check('每一单都用电影摄影 skill', any(n == skillbook.CINEMA for n, _ in skillbook.pick('风景', [], 0)) and skillbook.load(skillbook.CINEMA))
seg = dict(duration=5, first=None, last=None)
good = 'SHOT\nWide shot. The camera tracks left at 1 km/h; the lens stays at 85 mm for the whole shot. ' + 'Calm harbour water moves in small waves. ' * 3
check('写了焦段、没有变焦：通过', not [x for x in skillbook.lint(good, seg, 'muse') if 'mm' in x or 'zoom' in x], skillbook.lint(good, seg, 'muse'))
check('出现 zoom：要求换成推拉', any('zoom' in x for x in skillbook.lint(good + ' Slow zoom in on the boat.', seg, 'muse')))
check('没写焦段：不再强制（2026-12-22，焦段可选）', not any('mm' in x for x in skillbook.lint(good.replace('85 mm', 'a long lens'), seg, 'muse')))
check('分镜要点里有景别和运镜', '1. Shot sizes' in skillbook.beat_guide() and 'One motivated move' in skillbook.beat_guide())
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

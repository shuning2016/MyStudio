"""电影化后期（finishing.py）+ 环境声垫底（pipeline.mix_music）+ 电影摄影 skill 接进提示词。本机 ffmpeg 现场做小视频，不花钱。
运行：python3 tests/cinema_test.py"""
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
check('没写焦段：要求写', any('mm' in x for x in skillbook.lint(good.replace('85 mm', 'a long lens'), seg, 'muse')))
check('分镜要点里有景别和运镜', '1. Shot sizes' in skillbook.beat_guide() and 'One motivated move' in skillbook.beat_guide())
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

"""剪辑点踩音乐重拍 + 分镜按秒数排动作量（2026-12-20，都不花钱）。离线测试，用 ffmpeg 合成的节拍。"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'api')]
from pipeline import onsets, beat_offset, mix_music, probe, ffmpeg_bin
import planner

fails = []
def check(name, ok, info=''):
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else f'  {info}')); ok or fails.append(name)

td = Path(tempfile.mkdtemp())
def click(first, period=0.5, d=14):   # 第 first 秒起每 period 秒一下鼓点，底下垫一点和声
    f = td / f'c{first}.wav'
    subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    f"aevalsrc='0.05*sin(2*PI*220*t)+0.9*sin(2*PI*1000*t)*lt(mod(t-{first}+10,{period}),0.03)':s=44100:d={d}", str(f)], check=True)
    return f
c = onsets(click(0.3))
check('读得出鼓点（每 0.5 秒一下）', sum(1 for x in c if x > .5) >= 20, str(sum(1 for x in c if x > .5)))
off, hits = beat_offset(c, [2.0, 4.0, 7.0], 12)
check('音乐往后挪 0.25–0.30 秒，三个剪辑点都踩上', 0.24 <= off <= 0.31 and hits == 3, f'{off} {hits}')
check('本来就踩在拍上就不挪', beat_offset(c, [2.3, 4.8], 12) == (0.0, 2))
check('没有剪辑点（一个连续镜头）不动音乐', beat_offset(c, [], 12) == (0.0, 0))
check('开头结尾半秒内的剪辑点不算', beat_offset(c, [0.2, 11.8], 12) == (0.0, 0))
check('最多挪 0.8 秒（听不出来）', beat_offset(onsets(click(0.3, period=2.0)), [1.0], 12)[0] <= 0.8)
flat = td / 'flat.wav'; subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'anoisesrc=d=8:a=0.1', str(flat)], check=True)
check('没有明显节拍的音乐不乱挪', beat_offset(onsets(flat), [2.0, 5.0], 8)[1] <= 1)

vid = td / 'v.mp4'; subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=gray:s=320x180:d=10', '-c:v', 'libx264', str(vid)], check=True)
r = mix_music(vid, click(0.3).read_bytes(), 'wav', td / 'o.mp4', [2.0, 4.0, 7.0])
import pipeline; keep = pipeline.BEAT_CLEAR; pipeline.BEAT_CLEAR = 0   # 只为量成片里的拍子落在哪
out_beats = [i / 100 for i, x in enumerate(onsets(td / 'o.mp4')) if x > .5]; pipeline.BEAT_CLEAR = keep
check('配好的成片：剪辑点 2 秒处正好有一拍', r['hits'] == 3 and any(abs(b - 2.0) <= 0.03 for b in out_beats), f'{r} {out_beats[:6]}')
check('成片时长不变', abs(probe(td / 'o.mp4')['dur'] - 10) < 0.1)
# 有环境声的成片（Muse）走另一条混音路径，也要挪
vid2 = td / 'v2.mp4'; subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=gray:s=320x180:d=10', '-f', 'lavfi', '-i', 'anoisesrc=d=10:a=0.02',
                                      '-shortest', '-c:v', 'libx264', '-c:a', 'aac', str(vid2)], check=True)
r2 = mix_music(vid2, click(0.3).read_bytes(), 'wav', td / 'o2.mp4', [2.0, 4.0, 7.0])
check('带环境声的成片也踩点、时长不变', r2['hits'] == 3 and abs(probe(td / 'o2.mp4')['dur'] - 10) < 0.1, str(r2))
check('不给剪辑点就和以前一样', mix_music(vid, click(0.3).read_bytes(), 'wav', td / 'o3.mp4') == dict(offset=0, hits=0, cuts=0))
src = (ROOT / 'pipeline.py').read_text(encoding='utf-8') + (ROOT / 'segredo.py').read_text(encoding='utf-8')
import re   # noqa: E402
check('首次配乐和重拼配乐都把剪辑点传进去', src.count("mix_music(") >= 3 and len(re.findall(r"mix_music\([^\n]*t\.get\('cut_times'\)", src)) >= 2)
check('页面上显示踩上几个点', 't.beat?.hits' in (ROOT / 'simple.html').read_text(encoding='utf-8'))

# 分镜：每段说明带秒数，提示词里有动作量规则
d = planner.layout('kling', ['kling'], 3, 20)[2]
check('分镜段落说明带秒数', all('（这段约 10 秒）' in v for v in d.values()), str(d))
check('写分镜的规则：每 3 秒约一个主要动作', '每 3 秒只放一个主要动作' in (ROOT / 'planner.py').read_text(encoding='utf-8'))

print('\n' + ('全部通过' if not fails else f'失败 {len(fails)}')); sys.exit(1 if fails else 0)

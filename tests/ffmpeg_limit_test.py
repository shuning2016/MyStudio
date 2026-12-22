"""2026-12-22 Shuning：做视频时 ffmpeg 不停地启动、占满 CPU。
锁住三件事：出片的 ffmpeg 限线程+低优先级；同一文件不重复 probe；同一张图不重复缩。不联网、不花钱。
运行：python3 tests/ffmpeg_limit_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import os, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'api')]
import pipeline, planner   # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')

td = Path(tempfile.mkdtemp(prefix='fflimit_'))
real = os.environ.get('FFMPEG_REAL') or pipeline.ffmpeg_bin()
log = td / 'calls.log'
spy = td / 'spy.sh'
spy.write_text(f'#!/bin/bash\necho "$*" >> "{log}"\nexec "{real}" "$@"\n'); spy.chmod(0o755)

# ---------- 1 server 启动后 ffmpeg 走限流包装 ----------
saved = {k: os.environ.get(k) for k in ('FFMPEG_BIN', 'FFMPEG_REAL', 'FFMPEG_THREADS')}
for k in saved: os.environ.pop(k, None)
pipeline.limit_ffmpeg(threads=4)
wrap = os.environ.get('FFMPEG_BIN', '')
check('server 启动后 ffmpeg 换成限流包装、每个 4 线程', wrap.endswith('scripts/ffmpeg_lowcpu.sh') and os.environ.get('FFMPEG_THREADS') == '4' and Path(os.environ['FFMPEG_REAL']).exists(), wrap)
os.environ['FFMPEG_REAL'] = str(spy)
vid = td / 'v.mp4'
pipeline._run(['-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=24:duration=1', '-f', 'lavfi', '-i', 'sine=duration=1',
               '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(vid)])
calls = log.read_text().splitlines()
check('编码时线程数加在输出文件前面、滤镜也只 1 线程', calls and calls[-1].endswith(f'-threads 4 {vid}') and '-filter_threads 1' in calls[-1], calls[-1:])
check('限流后照样出片', vid.is_file() and pipeline.probe(vid)['dur'])
pipeline.limit_ffmpeg(threads=8)
check('已经指定了 ffmpeg 就不改', os.environ.get('FFMPEG_THREADS') == '4')

# ---------- 2 同一文件不重复 probe ----------
os.environ['FFMPEG_BIN'] = str(spy); log.write_text('')
pipeline._PROBED.clear()
a = pipeline.probe(vid); b = pipeline.probe(vid); c = pipeline.probe(vid)
check('同一个没改过的文件 probe 三次只开一次 ffmpeg', len(log.read_text().splitlines()) == 1 and a == b == c, log.read_text())
a['w'] = 1
check('返回的是副本，改了不影响下一次', pipeline.probe(vid)['w'] == 320)
os.utime(vid, ns=(1, 1)); pipeline.probe(vid)
check('文件变了重新读', len(log.read_text().splitlines()) == 2)

# ---------- 3 同一张图不重复缩 ----------
jpg = td / 'a.jpg'
subprocess.run([real, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=1600x900', '-frames:v', '1', str(jpg)], check=True)
data = jpg.read_bytes(); log.write_text(''); planner._SHRUNK.clear()
x = planner._shrink(data, 1024); y = planner._shrink(data, 1024)
n1 = len(log.read_text().splitlines())
planner._shrink(data, 640)
check('同一张图同尺寸缩两次最多开一次 ffmpeg，结果一样', n1 <= 1 and x == y and len(x) < len(data), n1)
check('换尺寸另记一份', len(planner._SHRUNK) == 2)

for k, v in saved.items():
    os.environ.pop(k, None)
    if v is not None: os.environ[k] = v
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

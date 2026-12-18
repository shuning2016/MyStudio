"""测试用：用 ffmpeg 现场生成的小视频（不进仓库）。"""
import functools, subprocess, tempfile
from pathlib import Path
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pipeline import ffmpeg_bin   # noqa: E402


@functools.lru_cache(maxsize=None)
def sample_mp4(seconds=2, audio=True, size='320x240', color='testsrc'):
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / 'v.mp4'
        args = [ffmpeg_bin(), '-hide_banner', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'{color}=size={size}:rate=24:duration={seconds}']
        if audio:
            args += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={seconds}', '-c:a', 'aac']
        args += ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-shortest', str(out)]
        subprocess.run(args, check=True)
        return out.read_bytes()

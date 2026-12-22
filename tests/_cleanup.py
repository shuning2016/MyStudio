"""测试跑完删掉自己建的临时目录（2026-12-22：一天的测试就留下约 3 GB 测试视频没删）。
每个用 tempfile.mkdtemp 的测试在最前面 `import _cleanup` 即可；程序本身用 TemporaryDirectory，不受影响。"""
import atexit, shutil, tempfile

_made = []
_mkdtemp = tempfile.mkdtemp


def _tracked(*a, **k):
    d = _mkdtemp(*a, **k)
    _made.append(d)
    return d


tempfile.mkdtemp = _tracked
atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in _made])

"""Compass 关掉某家通道（2027-01-01 实际发生：fal 没开通，Muse Video 2 全部 403）时，报错要说清是通道问题、指向能用的替代。"""
import sys
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent.parent / 'api')]
from _compass import friendly_reject
bad = 0
def check(name, ok, info=''):
    global bad; bad += not ok; print(('✓ ' if ok else '❌ ') + name, '' if ok else info)
raw = '{"retcode":40300,"message":"fal provider is not enabled for this project: abc"}'
m = friendly_reject('muse', 403, raw)
check('Muse 通道关了：说清原因、指向 Muse 我的账号', '通道' in m and 'Muse 我的账号' in m and '没有扣费' in m, m)
check('不把项目编号原样甩给用户', 'abc' not in m, m)
o = friendly_reject('kling', 403, raw)
check('别的工具同样的报错也说成通道问题', '通道' in o and '换别的工具' in o, o)
check('普通 403 照旧保留原文', friendly_reject('muse', 403, 'forbidden').startswith('提交被拒（HTTP 403）'))
print('全部通过' if not bad else f'失败 {bad} 项'); sys.exit(bool(bad))

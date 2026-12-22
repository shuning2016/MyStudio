"""2026-12-22 经验库第二版：去重、时间衰减、分模式、不把具体例子写进提示词、旧数据迁移。离线测试，内存库。
运行：python3 tests/lessons_v2_test.py"""
import json, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'api'), str(ROOT / 'tests')]
import _lessons
from _mvqueue import LocalDB

fails = []
def check(name, ok, info=''):
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else f'  {info}')); ok or fails.append(name)

DAY = 86400
rev = lambda *iss, verdict='minor': {'verdict': verdict, 'issues': [dict(seg=s, type=k, severity=v, desc=d) for s, k, v, d in iss]}
row = lambda db, tool, typ, mode='photo': {(x['mode'], x['tool'], x['type']): x for x in _lessons.view(db)}.get((mode, tool, typ))

# ======================= 1. 去重 =======================
db = LocalDB(':memory:')
_lessons.note_scout(db, 'kling', rev((1, '人物', 'high', '妈妈的脸变了')), job='J1', seg=2)        # 试拍第 3 段
_lessons.note_review(db, 'kling', rev((3, '人物', 'high', '妈妈的脸又变了')), job='J1')             # 成片第 3 段（同一处）
check('试拍和成片同一段同一类：只算一次', row(db, 'kling', '人物')['hits'] == 1, row(db, 'kling', '人物'))
for _ in range(3):   # 重做三轮，整片每轮都重新复核，没动的那段问题还在
    _lessons.note_review(db, 'kling', rev((3, '人物', 'high', 'x'), (1, '运镜', 'low', '推近')), job='J1')
check('每轮重做都把整片问题再报一遍：不重复计', row(db, 'kling', '人物')['hits'] == 1 and row(db, 'kling', '运镜')['hits'] == 1)
check('一部片不够门槛（要 ≥2 部片）', _lessons.hints(db, 'kling') == '' and row(db, 'kling', '人物')['n'] == 1 and not row(db, 'kling', '人物')['used'])
_lessons.note_review(db, 'kling', rev((1, '人物', 'low', 'y')), job='J1')
check('同一部片别的段同类问题：算新的一处，但还是一部片', row(db, 'kling', '人物')['hits'] == 2 and row(db, 'kling', '人物')['n'] == 1)
_lessons.note_review(db, 'kling', rev((2, '人物', 'high', '爸爸的脸变了')), job='J2')
check('第二部片也出现：够格写进提示词', row(db, 'kling', '人物')['n'] == 2 and '人物' in _lessons.hints(db, 'kling'))
tk = dict(issues=[dict(who='user', desc='佛珠太大')], triage=[])
_lessons.note_redo(db, 'kling', [(0, tk)], rev(), job='J2')
tk2 = dict(issues=[dict(who='user', desc='佛珠太大了')], triage=[])   # 同一段又重做一版，用户又写了一遍
_lessons.note_redo(db, 'kling', [(0, tk2)], rev(), job='J2')
check('用户指出的问题：同一部片同一段也只算一次', row(db, 'kling', _lessons.USER)['hits'] == 1)
check('没给任务号的老调用：照样记（不报错）', (_lessons.note_review(db, 'veo', rev((1, '物体', 'low', 'z'))), row(db, 'veo', '物体')['hits'])[1] == 1)

# ======================= 2. 衰减 =======================
db = LocalDB(':memory:')
now = time.time()
_lessons.note_review(db, 'kling', rev((1, '运镜', 'low', 'a')), job='A1', now=now - 60 * DAY)
_lessons.note_review(db, 'kling', rev((1, '运镜', 'low', 'b')), job='A2', now=now - 59 * DAY)
_lessons.note_review(db, 'kling', rev((1, '构图', 'low', 'c')), job='A3', now=now - 1 * DAY)
_lessons.note_review(db, 'kling', rev((1, '构图', 'low', 'd')), job='A4', now=now)
check('两个月前出现过的：分数衰减到门槛以下，不再写进提示词', '运镜' not in _lessons.hints(db, 'kling', now=now) and row(db, 'kling', '运镜')['n'] == 2, _lessons.hints(db, 'kling', now=now))
check('最近出现的：照写', '构图' in _lessons.hints(db, 'kling', now=now))
s_old, s_new = row(db, 'kling', '运镜')['score'], row(db, 'kling', '构图')['score']
check('分数按半衰期 14 天：14 天后减半', abs(_lessons.decay(14 * DAY) - .5) < 1e-9 and s_old < .2 < 1.5 < s_new, (s_old, s_new))
db = LocalDB(':memory:')
_lessons.note_review(db, 'kling', rev((1, '构图', 'low', 'c')), job='B1', now=now)
_lessons.note_review(db, 'kling', rev((1, '构图', 'low', 'd')), job='B2', now=now)
before = row(db, 'kling', '构图')['score']
_lessons.note_review(db, 'kling', rev(verdict='good'), job='B3', now=now)
mid = row(db, 'kling', '构图')
check('复核通过的片子：这一类没再出现，适度减分、记下近期没再出现', mid['score'] < before and mid['clean'] == 1, (before, mid))
_lessons.note_review(db, 'kling', rev(verdict='good'), job='B3', now=now)
check('同一部片复核多次只减一次', row(db, 'kling', '构图')['clean'] == 1)
_lessons.note_review(db, 'kling', rev(verdict='redo'), job='B9', now=now)
check('没通过的复核不减分', row(db, 'kling', '构图')['clean'] == 1)
_lessons.note_review(db, 'kling', rev(verdict='good'), job='B4', now=now)
_lessons.note_review(db, 'kling', rev(verdict='minor'), job='B5', now=now)
check('连着几部片都没再出现：退出提示词', '构图' not in _lessons.hints(db, 'kling', now=now), row(db, 'kling', '构图'))
check('别的模型的通过不影响', (_lessons.note_review(db, 'veo', rev(verdict='good'), job='B6', now=now), row(db, 'kling', '构图')['clean'])[1] == 3)
_lessons.note_review(db, 'kling', rev((1, '构图', 'high', '重做后反而切头了')), job='B5', now=now)
check('同一部片先记了没再出现、重做后的复核又报了这一类：撤掉那笔没再出现', row(db, 'kling', '构图')['clean'] == 2, row(db, 'kling', '构图'))
_lessons.note_review(db, 'kling', rev(verdict='good'), job='B5', now=now)
check('撤掉后同一部片不会再记成没再出现', row(db, 'kling', '构图')['clean'] == 2)
check('试拍单段的检查不算整片通过', (_lessons.note_scout(db, 'kling', rev(verdict='good'), job='B7', seg=0, now=now), row(db, 'kling', '构图')['clean'])[1] == 2)

# 改法有效：之后 ≥2 部片没再出现才算
db = LocalDB(':memory:')
_lessons.note_review(db, 'kling', rev((1, '肢体', 'high', '手指多了')), job='C1', now=now - 3 * DAY)
tk = dict(issues=[dict(who='ai', type='肢体', desc='手指多了')], triage=[dict(edits=[dict(zh='原来「waves hand」→ 现在「hands stay in pockets」')])])
_lessons.note_redo(db, 'kling', [(0, tk)], rev(), job='C1', now=now - 3 * DAY)
r = row(db, 'kling', '肢体')
check('重做后那段好了：记下改法，但还只是待验证', r['fix'] and r['fix'][0]['text'].startswith('原来') and not r['fix'][0]['proven'], r)
_lessons.note_review(db, 'kling', rev((1, '构图', 'low', 'x')), job='C2', now=now - 2 * DAY)
check('之后只有 1 部片没再出现：还不算有效', not row(db, 'kling', '肢体')['fix'][0]['proven'])
_lessons.note_review(db, 'kling', rev((2, '肢体', 'high', '又多了')), job='C3', now=now - 1 * DAY)
check('之后又出现了：不算', not row(db, 'kling', '肢体')['fix'][0]['proven'])
_lessons.note_review(db, 'kling', rev((1, '构图', 'low', 'x')), job='C4', now=now)
r = row(db, 'kling', '肢体')
check('之后有 2 部片没再出现、但中间又出现过一次：仍不算（要从最后一次出现往后数）', not r['fix'][0]['proven'], r)
_lessons.note_review(db, 'kling', rev(verdict='minor'), job='C5', now=now + 1)
_lessons.note_review(db, 'kling', rev(verdict='redo'), job='C6', now=now + 2)
check('最后一次出现之后 ≥2 部片都没再出现：改法算有效', row(db, 'kling', '肢体')['fix'][0]['proven'], row(db, 'kling', '肢体'))

# ======================= 3. 不注入具体例子原文 =======================
db = LocalDB(':memory:')
for j in ('D1', 'D2'):
    _lessons.note_review(db, 'kling', rev((1, '物体', 'high', '奶奶手里的红色佛珠变成了绿色'), (2, '人物', 'high', '小女儿的雨衣颜色变了')), job=j, now=now)
tk = dict(issues=[dict(who='ai', type='物体', desc='佛珠')], triage=[dict(edits=[dict(zh='原来「red prayer beads」→ 现在「small dark beads held still」')])])
_lessons.note_redo(db, 'kling', [(0, tk)], rev(), job='D2', now=now)
h = _lessons.hints(db, 'kling', now=now)
check('提示词里有类别和一句通用英文规则', '物体' in h and '人物' in h and _lessons.RULES['物体'] in h and _lessons.RULES['人物'] in h, h)
check('提示词里不带某部片的具体内容（例子、改法原文都不带）', not any(w in h for w in ['佛珠', '奶奶', '雨衣', '女儿', 'prayer beads', '原来', '出现']), h)
check('页面清单里仍然看得到具体例子和改法', '奶奶手里的红色佛珠变成了绿色' in row(db, 'kling', '物体')['eg'] and 'red prayer beads' in row(db, 'kling', '物体')['fix'][0]['text'])
check('没见过的类型（AI 自己编的）：用兜底的通用规则，不带原文', (_lessons.note_review(db, 'kling', rev((1, '奇怪类', 'low', '具体描述')), job='D1', now=now),
      _lessons.note_review(db, 'kling', rev((1, '奇怪类', 'low', '具体描述')), job='D2', now=now), _lessons.rule('奇怪类'))[2] == _lessons.RULES['其他'])

# ======================= 4. 分模式 =======================
db = LocalDB(':memory:')
for j in ('E1', 'E2'):
    _lessons.note_review(db, 'kling', rev((1, '画风', 'high', '画风变了')), job=j, mode='anime', now=now)
    _lessons.note_review(db, 'kling', rev((1, '照片', 'high', '和原照片不像')), job=j + 'p', now=now)
check('记录时带模式：同一模型同一类在两种模式下分开记', row(db, 'kling', '画风', 'anime')['n'] == 2 and row(db, 'kling', '画风') is None and row(db, 'kling', '照片', 'anime') is None)
check('照片模式只取照片的经验', '照片' in _lessons.hints(db, 'kling', 'photo', now=now) and '画风' not in _lessons.hints(db, 'kling', 'photo', now=now))
check('动画模式不读经验库（不串照片经验，也暂不读动画自己的）', _lessons.hints(db, 'kling', 'anime', now=now) == '')
check('不给模式默认是照片', _lessons.hints(db, 'kling', now=now) == _lessons.hints(db, 'kling', 'photo', now=now))
r_src = (ROOT / 'segredo.py').read_text(encoding='utf-8'); w_src = (ROOT / 'worker.py').read_text(encoding='utf-8')
check('重做整段重写时按这一单的模式取经验', "lessons=self.hints(tool, job['params'].get('mode'))" in r_src and 'hints=lambda tool, mode=None:' in r_src)
check('Mac 记账带任务号和模式；试拍记真实段号', "job=job['id']" in w_src and "note_scout(db, t['tool'], r, job=job_id" in w_src and "job=job['id']" in r_src)

# ======================= 5. 停用开关仍可用 =======================
db = LocalDB(':memory:')
for j in ('F1', 'F2'):
    _lessons.note_review(db, 'kling', rev((1, '调色', 'low', 'x')), job=j, now=time.time())
_lessons.toggle(db, 'kling', '调色', True)
check('停用：不写进提示词', '调色' not in _lessons.hints(db, 'kling') and row(db, 'kling', '调色')['off'])
_lessons.toggle(db, 'kling', '调色', False)
check('恢复：又写进提示词', '调色' in _lessons.hints(db, 'kling'))
try:
    _lessons.toggle(db, 'kling', '调色', True, mode='anime'); ok = False
except LookupError:
    ok = True
check('按模式停用：别的模式没有这条就报错', ok)
from lessons import handle as lessons_api
check('接口：清单带模式；停用可带模式（不带默认照片）', lessons_api(db)['items'][0]['mode'] == 'photo'
      and lessons_api(db, {'op': 'toggle', 'tool': 'kling', 'type': '调色', 'off': True, 'mode': 'photo'})['items'][0]['off'])
html = (ROOT / 'studio.html').read_text(encoding='utf-8')
check('页面：停用按钮带上模式', 'data-lm=' in html and 'mode:b.dataset.lm' in html)

# ======================= 6. 旧数据迁移 =======================
db = LocalDB(':memory:')
old = {'v': 1, 'tools': {'kling': {'人物': {'n': 7, 'high': 5, 'eg': ['妈妈的脸变了'], 'fix': ['原来 a → 现在 b'], 'off': True, 'at': now - DAY},
                                  '运镜': {'n': 3, 'high': 0, 'eg': ['推近'], 'fix': [], 'off': False, 'at': now - DAY}}}}
db.q('INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES (?,?,?)', ['lessons', now, json.dumps(old, ensure_ascii=False)])
r = row(db, 'kling', '人物')
check('旧数据读得出来，归到照片模式；停用状态、例子、改法都保留', r and r['off'] and r['eg'] == ['妈妈的脸变了'] and r['fix'][0]['text'] == '原来 a → 现在 b' and not r['fix'][0]['proven'], r)
check('旧的重复计数不再算数：整个旧记录只当一部片', r['n'] == 1 and row(db, 'kling', '运镜')['n'] == 1 and r['old_n'] == 7)
check('旧数据单独不够格进提示词', _lessons.hints(db, 'kling', now=now) == '')
_lessons.note_review(db, 'kling', rev((1, '运镜', 'low', '又推近')), job='G1', now=now)
check('旧数据 + 一部新片：够格', '运镜' in _lessons.hints(db, 'kling', now=now) and row(db, 'kling', '运镜')['n'] == 2)
d = json.loads(db.q('SELECT info FROM MyVideoWorker WHERE id=?', ['lessons'])[0][0]['info'])
check('写回去是新格式（第 2 版，按模式分）', d['v'] == 2 and 'tools' not in d and 'kling' in d['modes']['photo'], list(d))
check('仍只用 MyVideoWorker 的 lessons 一行', db.q('SELECT id FROM MyVideoWorker')[0] == [{'id': 'lessons'}])
check('坏数据不报错', (db.q('UPDATE MyVideoWorker SET info=? WHERE id=?', ['{坏', 'lessons']), _lessons.view(db))[1] == [] and _lessons.hints(None, 'kling') == '')

print('\n' + ('全部通过' if not fails else f'失败 {len(fails)}')); sys.exit(1 if fails else 0)

"""接缝四处确定的修复（2026-12-22 一部 5 镜动画的真实数据）：台词按实测语速留够时间、说不完先往前挪不说到下一镜、
分镜秒数按所选模型的最短时长排、复核不把片名当字幕、远景里前面在场的人不见了要提醒。不联网、不花钱。
运行：python3 tests/seam_fixes_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import json, os, sys, tempfile
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
from _anime import _need, shot_floor, floor_shots, notes_of, fit   # noqa: E402
from sound import Sound, settle, TAIL          # noqa: E402
from planner import Planner                    # noqa: E402
from media_fixture import sample_mp4           # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')


# ---------- 1 台词要几秒：按实测语速 ----------
# 真实配音：8 个字的「要做有礼貌的狗狗！」念了 3.6 秒，「外面不许吵架」那句 8 个字 2.8 秒；原来按每秒 4.5 字只算 1.8 秒
check('8 个字的台词至少算 2.7 秒（原来只算 1.8 秒）', _need('妹妹：要做有礼貌的狗狗！') >= 2.7, _need('妹妹：要做有礼貌的狗狗！'))
check('没写是谁说的不念，不占时间', _need('要做有礼貌的狗狗！') == 0)
secs, _ = fit([dict(sec=3, line='妹妹：要做有礼貌的狗狗！')], 3)
check('有 8 字台词的镜头至少 4 秒', secs[0] >= 4, secs)

# ---------- 2 一镜里说不完：先往前挪，不说到下一镜 ----------
f = Path(tempfile.mkdtemp()) / 'v.wav'; f.write_bytes(b'')
v = Sound._layout([(f, 3.6)], 1.0, 4.0, 0.0, '要做有礼貌的狗狗！')
end = v[0]['at'] + v[0]['dur']
check('4 秒的镜头、3.6 秒的台词：提前开口，说完离切点还留空', v[0]['at'] < 1.0 and end <= 4.0 - TAIL + 1e-6 and v[0]['dur'] == 3.6, v)
v = Sound._layout([(f, 1.0)], 1.0, 4.0, 0.0, '这才乖嘛！')
check('放得下的台词不挪', v[0]['at'] == 1.0, v)
v = Sound._layout([(f, 2.0)], 2.5, 4.0, 1.5, '下一句')
check('往前挪也不压上一句（上一句延续到 1.5 秒）', v[0]['at'] >= 1.5, v)

# 真实那部：镜头实际切点 4.0/7.5/11.167/15.167，第 4 镜台词按旧算法排在 1.0 秒、长 3.14 秒，说到了第 5 镜
cues = [dict(voice=[], sfx=[]), dict(voice=[], sfx=[]), dict(voice=[dict(f='a', at=.6, dur=2.8, text='x')], sfx=[]),
        dict(voice=[dict(f='b', at=1.0, dur=3.14, text='y')], sfx=[]), dict(voice=[dict(f='c', at=1.8, dur=.83, text='z')], sfx=[])]
new, over = settle(cues, [0, 4.0, 7.5, 11.167, 15.167, 19.17])
q4 = new[3]['voice'][0]
check('按真实切点再理一遍：第 4 镜台词说完在切点之前，没有说到第 5 镜', not over and 11.167 + q4['at'] + q4['dur'] <= 15.167 - TAIL + 1e-6, (over, q4))
check('不该动的台词不动', new[2]['voice'][0]['at'] == .6 and new[4]['voice'][0]['at'] == 1.8)

# ---------- 3 分镜秒数按所选模型的最短时长 ----------
check('Muse（我的账号）一段最短 4 秒', shot_floor(['museapp']) == 4)
check('没选模型按 3 秒', shot_floor([]) == 3)
sb = dict(shots=[dict(sec=3), dict(sec=5)])
check('补到 4 秒，只加不减', [s['sec'] for s in floor_shots(sb, ['museapp'])['shots']] == [4, 5])
check('可灵最短 3 秒，不用补', floor_shots(sb, ['kling']) is sb)
secs, _ = fit([dict(sec=3, line='') for _ in range(5)], 15, lo=shot_floor(['museapp']))
check('选了 Muse 写分镜：每镜都按 4 秒排', min(secs) >= 4, secs)


# ---------- 4 远景里前面在场的人不见了：提醒 ----------
def shot(who, cam, action='走', frame='画面', loc='S1'):
    return dict(sec=4, loc=loc, who=who, extras=[], frame=frame, action=action, cam=cam, line='', end='', items=[], tone='', sfx=[], fade=False)
cast = [dict(name=n) for n in ('爸爸', '妈妈', '姐姐', '妹妹', '小黑')]
shots = [shot(['爸爸', '妈妈', '姐姐', '妹妹', '小黑'], '远景；镜头跟着平移'), shot(['小黑', '妹妹'], '中景；推近'),
         shot(['妈妈', '小黑'], '近景；不动'), shot(['小黑', '妹妹', '姐姐'], '中景；推向小黑'),
         shot(['爸爸', '妹妹', '小黑'], '远景；镜头升高拉远', action='两拨人交错，妹妹朝爸爸比耶')]
notes = notes_of(dict(shots=shots, cast=cast))
check('最后一镜是远景，妈妈、姐姐不见了：提醒', any('第 5 镜' in x and '妈妈' in x and '姐姐' in x for x in notes), notes)
check('近景只拍一部分人：不提醒；中景要有交代', not any('第 3 镜' in x for x in notes if '凭空消失' in x) and any('第 2 镜' in x and '爸爸' in x for x in notes), notes)
shots[4] = shot(['爸爸', '妹妹', '小黑'], '远景；镜头升高拉远', action='妈妈和姐姐先往右走远，爸爸和妹妹跟上')
check('动作里交代了他们去哪：不提醒', not any('凭空消失' in x and '第 5 镜' in x for x in notes_of(dict(shots=shots, cast=cast))))
shots[4] = shot(['爸爸', '妹妹', '小黑'], '远景', loc='S2')
check('换了场景：不提醒', not any('凭空消失' in x and '第 5 镜' in x for x in notes_of(dict(shots=shots, cast=cast))))

# ---------- 5 复核：片头的片名不是台词字幕 ----------
pl = Planner('b', 't', claude_key='personal', log=lambda *a: None); v = Path(tempfile.mkdtemp()) / 'v.mp4'; v.write_bytes(sample_mp4(5, False)); seen = []
iss = lambda fr, d: dict(seg=1, t=fr[0], frames=fr, severity='high', type='文字', desc=d, fix='x')
pl.chat = lambda c, **k: (seen.append(c), json.dumps(dict(verdict='redo', summary='s', issues=[
    iss([0.75, 1.5], '第1段没有台词，但一直挂着字幕「小黑，不许吵架」，这句是第3段的台词'), iss([3.5, 3.75], '狗的尾巴被画框切掉')])))[1]
r = pl.review(v, '想法', {'shots': [{}]}, [dict(duration=5, beat='b', local=str(v))], [], title='小黑，不许吵架')
text = seen[-1][0]['text']
check('复核提示里说明片名字卡', '小黑，不许吵架' in text and '片名' in text)
check('说片名是字幕问题的那条不收，别的照收', [x['desc'] for x in r['issues']] == ['狗的尾巴被画框切掉'], r['issues'])
r = pl.review(v, '想法', {'shots': [{}]}, [dict(duration=5, beat='b', local=str(v))], [])
check('没有片名时照常收', len(r['issues']) == 2)

print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

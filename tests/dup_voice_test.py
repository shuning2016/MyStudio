"""2026-12-22 两个问题：同一画面出现两个牵柴犬的路人；台词没有声音或被盖住。不联网、不花钱。
运行：python3 tests/dup_voice_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import contextlib, io, json, subprocess, sys, tempfile
from pathlib import Path
with contextlib.redirect_stdout(io.StringIO()):
    import anime_test as T                    # noqa: E402
from _job import read_job                     # noqa: E402
from animator import cast_line                # noqa: E402
import sound, pipeline                        # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra if not cond else '')

# ---------- 1 角色只出现一次 ----------
check('人数写清楚：几个角色、都在第一帧、没人再进来、不会出现两次', 'Exactly 3 characters' in cast_line(dict(who=['小明', '阿花'], extras=['一只棕色柴犬'])) and 'appears twice' in cast_line(dict(who=['小明'], extras=[])))
check('空镜头：写明没有人和动物', 'no people and no animals' in cast_line(dict(who=[], extras=[])))
db, me, blob, vid, ai, w, L = T.setup()
j = T.A(me, op='new', story='x', duration=15); jid = j['id']; T.drain(w); T.A(me, op='draw', id=jid); T.drain(w)
q = T.A(me, op='quote', id=jid, tool='kling'); T.A(me, op='make', id=jid, tool='kling', expect=q['usd'], accept_problems=True); T.drain(w); j = read_job(me, jid)
sb = j['params']['storyboard']; segs = j['tasks'][0]['segs']
check('每一镜交给视频模型的话最后都带人数这一句（代码加，不靠模型记得写）', all(s['prompt_en'].endswith(cast_line(sb['shots'][s['i']])) for s in segs) and all(cast_line(sb['shots'][x['task']['seg']]) in x['prompt'] for x in vid.full), [s['prompt_en'][-80:] for s in segs])
from animator import Anime   # noqa: E402
check('写提示词的规则里：远处很小的角色要写成走过来，不能写成新出现的', all('say they walk closer from there' in Anime._direct_rules(x, 900, True) for x in ('museapp', 'kling', 'seedance')))

# ---------- 2 有台词就一定有配音 ----------
check('正常出片：有台词的镜头都配了音', any(q.get('voice') for q in j['tasks'][0]['cues']) and j['tasks'][0]['cine'].get('voiced'), j['tasks'][0].get('cine'))
k = T.A(me, op='reopen', id=jid)['id']; q = T.A(me, op='quote', id=k, tool='kling'); T.A(me, op='make', id=k, tool='kling', expect=q['usd'], accept_problems=True)
r = db.q('SELECT tasks FROM MyVideoJob WHERE id=?', [k])[0][0]; ts = json.loads(r['tasks'])
for s in ts[0]['segs']:   # 模拟提示词已经写好、视频已经提交（重启后接着做、拼片这类情况）：写提示词那一步会跳过，配音以前也跟着没做
    s.update(prompt_en='SCENE\nA room.\n' + 'The boy looks up. ' * 10, task_id=None)
db.q('UPDATE MyVideoJob SET tasks=? WHERE id=?', [json.dumps(ts), k]); T.drain(w); t = read_job(me, k)['tasks'][0]
check('提示词那一步跳过了：照样补上配音', any(q.get('voice') for q in t.get('cues') or []) and t['cine'].get('voiced'), (t.get('cine'), t.get('warn')))

# ---------- 3 说话时背景让开 ----------
with tempfile.TemporaryDirectory() as td:
    td = Path(td); ff = pipeline.ffmpeg_bin()
    bed = td / 'bed.wav'; subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'anoisesrc=d=6:c=pink:a=0.3', str(bed)], check=True)   # 粉噪声代替 Muse 原声（含人声频段）
    talk = td / 't.wav'; subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=800:d=1.5', '-af', 'volume=-10dB', str(talk)], check=True)
    sil = td / 's.wav'; subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '1.5', str(sil)], check=True)
    mk = lambda f, tag: sound.mix(bed, [dict(voice=[dict(f=str(f), at=2.0, dur=1.5, text='x')], sfx=[])], [0], 6, td / f'{tag}.wav', td / tag if (td / tag).mkdir() is None else None)
    a, b = mk(talk, 'a'), mk(sil, 'b')
    band = lambda f, s, d, pre: pipeline.lufs(f, pre, s, d)
    mid = lambda f, s: band(f, s, 1.0, 'highpass=f=300,lowpass=f=3400')
    low = lambda f, s: band(f, s, 1.0, 'lowpass=f=200')
    check('说话时背景的人声频段让开 12 dB 以上（原来 6 dB，台词听得清）', mid(b, 0.5) - mid(b, 2.3) >= 12, (mid(b, 0.5), mid(b, 2.3)))
    check('低频（浪声、脚步）只让开约 6 dB，环境声不会整个没了', 3 <= low(b, 0.5) - low(b, 2.3) <= 9, (low(b, 0.5), low(b, 2.3)))
    check('不说话的时候背景音量不变', abs(band(a, 4.5, 1.0, '') - band(b, 4.5, 1.0, '')) < 1 and abs(band(b, 0.3, 1.0, '') - band(b, 4.6, 1.0, '')) < 2)
    check('说话时台词比背景（人声频段）高 18 dB 以上', mid(a, 2.3) - mid(b, 2.3) >= 18, (mid(a, 2.3), mid(b, 2.3)))

print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

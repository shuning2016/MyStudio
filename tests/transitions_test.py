"""转场：导演提示词的 HANDOFF 块检查 + 拼接时修接缝（剪停住的帧、补亮度差、极短溶接）。"""
import os, subprocess, sys, tempfile
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), 'api'), HERE]
import skillbook, pipeline                       # noqa: E402
from pipeline import ffmpeg_bin, probe, stitch, seam_plan, _yavg   # noqa: E402

ok = True
def check(name, cond, info=''):
    global ok
    ok &= bool(cond); print(('✓ ' if cond else '✗ ') + name + ('' if cond else f'  ←  {info}'))

# ---- skill 和提示词规则 ----
names = lambda ch: [n for n, _ in skillbook.pick('一家人在河边散步', [{'people': 1}], 2, ch)]
check('多段拼接时挑上转场 skill', 'mystudio-transitions' in names(True))
check('单段不挑转场 skill', 'mystudio-transitions' not in names(False))
check('转场 skill 原文能读到', len(skillbook.load('mystudio-transitions')) > 2000)
check('分镜指南里有接缝原则', 'mid-motion' in skillbook.beat_guide().lower() or 'HANDOFF' in skillbook.beat_guide())
hr = skillbook.house_rules('kling', 'music', 0, True)
check('多段时规则要求 HANDOFF IN / OUT，不再说“封闭文档”', 'HANDOFF IN' in hr and 'HANDOFF OUT' in hr and 'sealed' not in hr)
check('单段时不要求 HANDOFF', 'Every segment that follows' not in skillbook.house_rules('kling', 'music', 0, False))

BASE = 'SCENE\nA family walks by the river. first-frame photo 1, last-frame photo 2.\n\nACTION\nThey walk forward together, the child skipping ahead.\n'
IN = '\nHANDOFF IN\nPicks up exactly where the previous segment left off: slow dolly forward at 2 km/h already in progress; the family mid-stride.\n'
OUT_OK = '\nHANDOFF OUT\nThrough the final second: slow dolly forward at 2 km/h, still moving; the family mid-stride; light stays 5600K from camera left.\n'
OUT_BAD = '\nHANDOFF OUT\nThe camera slows to a stop and settles on the final frame.\n'
seg = lambda p, n: dict(duration=10, first=0, last=1, has_prev=p, has_next=n)
L = lambda txt, s: skillbook.lint(txt, s, 'kling')
check('中间段没写 HANDOFF 块：不再强制（2026-12-22）', not [x for x in L(BASE, seg(True, True)) if 'HANDOFF' in x], L(BASE, seg(True, True)))
check('中间段两块齐全且一直在动：不报', not [x for x in L(BASE + IN + OUT_OK, seg(True, True)) if 'HANDOFF' in x], L(BASE + IN + OUT_OK, seg(True, True)))
bad = L(BASE + IN + OUT_BAD, seg(True, True))
check('HANDOFF OUT 里写“停住 / settle”：报出来', any('keep the motion alive' in x for x in bad), bad)
check('第一段只写 OUT、最后一段只写 IN：都不报', not [x for x in L(BASE + OUT_OK, seg(False, True)) + L(BASE + IN, seg(True, False)) if 'HANDOFF' in x])
check('ACTION 里的 stop 不算（只查 HANDOFF OUT 块）', not [x for x in L(BASE + 'The child stops to wave.\n' + IN + OUT_OK, seg(True, True)) if 'HANDOFF' in x])


# ---- 拼接修接缝 ----
def clip(path, vf, seconds=2, audio=True):
    a = [ffmpeg_bin(), '-hide_banner', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size=320x240:rate=24:duration={seconds}']
    if audio:
        a += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={seconds + 1}']
    a += ['-vf', vf, '-c:v', 'libx264', '-pix_fmt', 'yuv420p']
    a += (['-c:a', 'aac', '-shortest'] if audio else ['-an'])
    subprocess.run(a + [str(path)], check=True)
    return path

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    a = clip(td / 'a.mp4', 'tpad=stop_mode=clone:stop_duration=0.4')         # 段尾 0.4 秒停住（模型减速到末帧的那种）
    b = clip(td / 'b.mp4', 'eq=brightness=-0.06')                              # 下一段整体暗一点
    plan = seam_plan([a, b], 24)
    check('段尾停住的帧被量出来并剪掉（约 0.4 秒）', 8 <= plan[0]['tail'] <= 12, plan)
    check('最后一段段尾不剪', plan[1]['tail'] == 0, plan)
    check('下一段偏暗：给它补亮度（正值）', plan[1]['gain'] > 0.02, plan)
    out = stitch([a, b], td / 'o.mp4')
    d = probe(out)['dur']
    want = 2.4 + 2 - plan[0]['tail'] / 24 - plan[1]['head'] / 24 - pipeline.XFADE
    check('成片时长 = 两段 − 剪掉的帧 − 溶接', abs(d - want) < 0.1, (d, want))
    mo = _yavg(out, 24, ',tblend=all_mode=difference')
    seam = int((2.4 - plan[0]['tail'] / 24) * 24)
    win = mo[seam - 16: seam + 4]
    check('接缝前不再有连续停住的帧', not any(all(x < 0.3 for x in win[k:k + 5]) for k in range(len(win) - 4)), [round(x, 2) for x in win])
    check('有声音', probe(out)['audio'])
    plain = stitch([a, b], td / 'p.mp4', smooth=False)
    check('smooth=False 退回原来的直接拼（时长不变）', abs(probe(plain)['dur'] - 4.4) < 0.1, probe(plain)['dur'])
    snap = clip(td / 's.mp4', 'tpad=stop_mode=clone:stop_duration=0.3', audio=False)
    jump = clip(td / 'j.mp4', 'hue=h=90', seconds=1, audio=False)
    pipeline._run(['-i', str(snap), '-i', str(jump), '-filter_complex', '[0:v][1:v]concat=n=2:v=1[v];[v]trim=end_frame=' + str(int(2.3 * 24) + 3) + '[o]', '-map', '[o]', str(td / 'sj.mp4')])
    sp = seam_plan([td / 'sj.mp4', b], 24)
    check('先停住、最后 3 帧猛跳到末帧：停住和猛跳一起剪掉', 9 <= sp[0]['tail'] <= 11, sp)
    na = clip(td / 'na.mp4', 'null', audio=False)
    check('没声音的段也能拼', not probe(stitch([na, b], td / 'n.mp4'))['audio'])
    one = stitch([a], td / 'one.mp4')
    check('只有一段：照原样转码，不剪', abs(probe(one)['dur'] - 2.4) < 0.1, probe(one)['dur'])

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

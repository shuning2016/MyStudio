"""动画专业功能：配音/音效规则、分镜自查、结束画面、动态样片、单镜试拍、混音、状态提示。假接口 + ffmpeg，不连外部服务。
运行：python3 tests/anime_pro_test.py"""
import base64, json, os, re, sys, tempfile, time, wave
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import anime_test as T                            # noqa: E402  复用同一套假接口（导入时会先跑一遍它自己的检查）
from _anime import clean, speakers, spoken, notes_of, handle_post, roster   # noqa: E402
from _mvqueue import LocalDB, worker_note         # noqa: E402
from _job import read_job                          # noqa: E402
from pipeline import probe                        # noqa: E402
from fakes import Resp                            # noqa: E402
import sound                                      # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def pcm(sec=1.0):
    import math
    return b''.join(int(8000 * math.sin(i / 10)).to_bytes(2, 'little', signed=True) for i in range(int(24000 * sec)))


class AI(T.AI):
    def __init__(self):
        super().__init__(); self.tts = 0; self.direct_asks = []
    def post(self, url, headers=None, json=None, timeout=None):
        if '-tts:' in url:
            self.tts += 1
            return Resp(200, {'candidates': [{'content': {'parts': [{'inlineData': {'mimeType': 'audio/L16;codec=pcm;rate=24000', 'data': base64.b64encode(pcm(1.2)).decode()}}]}}], 'usageMetadata': {'priceCostUsd': 0.001}})
        if 'one image-to-video prompt per shot' in str(json):
            self.direct_asks.append(str(json))
        return super().post(url, headers, json, timeout)


db, me, blob, vid, ai0, w, L = T.setup(); ai = AI(); w.anime.post = ai.post; w.planner.post = ai.post
r = roster(me, 'C')
sb = dict(T.BOARD, cast=[dict(name='小明', outfit='校服', voice='boy', how='a shy boy'), dict(name='阿花', outfit='', voice='')],
          shots=[dict(sec=4, loc='L1', who=['小明'], frame='站着', action='抬头', cam='中景', line='小明：我的饼干到底去哪里了呢？究竟是谁偷偷吃掉的', sfx=[dict(name='叮', at=9), dict(name='不存在', at=1)], end='手里拿着空盘'),
                 dict(sec=5, loc='L1', who=['小明', '阿花'], frame='两个', action='看狗', cam='中景', line='全家：阿花！', fade=True),
                 dict(sec=5, loc='L1', who=['小明', '阿花'], frame='一个', action='笑', cam='中景', line='旁白：完', fade=True)])
c = clean(sb, r)
s0, s1, s2 = c['shots']
check('台词长：镜头自动加长到能说完', s0['sec'] >= 5, str(s0['sec']))
check('音效：不认识的去掉，时间夹在镜头里', [x['name'] for x in s0['sfx']] == ['叮'] and s0['sfx'][0]['at'] <= s0['sec'] - .2)
check('第一镜不能淡入', s0['fade'] is False and s1['fade'] is True)
check('谁说的话谁念；「全家」由在场会说话的人一起念，被喊的除外', speakers(c, s0) == ['小明'] and speakers(c, s1) == ['小明'] and speakers(c, s2) == [])
check('字幕里念的部分去掉「谁：」', spoken(s1['line']) == '阿花！' and spoken('没有冒号') == '')
check('分镜自查：同景别同人提醒跳切', any('景别一样' in x for x in c['warns']), str(c['warns']))
check('说话的人不在画面里会提醒', any('画外音' in x for x in notes_of(dict(c, shots=[dict(s0, who=['阿花'])]))))

# 混音：台词 + 音效 + 音乐
with tempfile.TemporaryDirectory() as td:
    S = sound.Sound('https://compass.test', 'tok', post=ai.post, retry_s=0, log=lambda *a: None)
    cues, errs = S.cues(c, td)
    check('每句台词配音、音效合成出来', ai.tts == 2 and len(cues[0]['voice']) == 1 and len(cues[0]['sfx']) == 1 and not errs, str(errs))
    n = ai.tts; S.cues(c, td); check('同一句台词不重复花钱', ai.tts == n)
    vid0 = Path(td) / 'v.mp4'; vid0.write_bytes(T.sample_mp4(5, True, '640x360'))
    out = Path(td) / 'o.wav'; got = sound.mix(vid0, cues[:1], [0], 5, out, td)
    check('混出来的声音和视频一样长', got and abs(sound.probe_audio(out) - 5) < .2)
    # 台词要明显盖过音乐（2026-12-19 样片：台词只比音乐高 2–5 LU，手机上听不清）
    import subprocess as sp
    bed = Path(td) / 'bed.mp4'; sp.run([T.ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=s=320x240:d=8', '-f', 'lavfi', '-i', 'anoisesrc=d=8:c=pink:a=0.3', '-shortest', '-c:v', 'libx264', '-c:a', 'aac', str(bed)], check=True)
    loud = lambda f, a, b: sound.lufs(sp.run([T.ffmpeg_bin(), '-v', 'error', '-y', '-ss', str(a), '-t', str(b - a), '-i', str(f), str(Path(td) / f'cut{a}.wav')]) and Path(td) / f'cut{a}.wav')
    q = [dict(voice=[dict(f=cues[0]['voice'][0]['f'], at=1.0, dur=1.2, text='x')], sfx=[])]
    out2 = sound.mix(bed, q, [0], 8, Path(td) / 'm.wav', td)
    sp_l, bg_l = loud(out2, 1.1, 2.1), loud(out2, 4, 7.5)
    check('台词比音乐至少高 8 LU，台词在 -14 左右', sp_l - bg_l >= 8 and abs(sp_l + 14) <= 2.5, f'台词 {sp_l} / 音乐 {bg_l}')
    check('说话时音乐让开的表达式', sound.duck_expr([]) == '1' and 'max(' in sound.duck_expr([(1, 2), (5, 6)]))
    check('合成的 9 种音效都能做出来', all(S.effect(k, td, {}).is_file() for k in sound.SYNTH))

# 结束画面、动态样片、试拍（真流程）
j = T.A(me, op='new', story='x', duration=15); jid = j['id']; T.drain(w)
p = read_job(me, jid)['params']; b = dict(p['storyboard']); b['cast'] = [dict(x, voice='boy' if x['name'] == '小明' else '') for x in b['cast']]
b['shots'][0] = dict(b['shots'][0], end='小明手里拿着空盘子', sfx=[dict(name='咚', at=1)])
T.A(me, op='draw', id=jid, storyboard=b); T.drain(w); j = read_job(me, jid); p = j['params']
check('结束画面画好了，用开始画面去改', j['status'] == 'drawn' and p['ends']['0']['v'] and any('CLOSING FRAME' in t and 'PREVIOUS VERSION, edit' in t for t in (' '.join(x.get('text', '') for x in r if isinstance(x, dict)) for r in ai.refs)), str(j.get('error')))
T.A(me, op='animatic', id=jid); T.drain(w); j = read_job(me, jid); a = j['params'].get('animatic') or {}
check('动态样片做好，时长等于分镜总秒数', j['status'] == 'drawn' and a.get('url') and abs(a['dur'] - sum(s['sec'] for s in j['params']['storyboard']['shots'])) < .5, str(j.get('error')) + str(a))
check('样片的配乐留下来，正式成片直接用', any(Path(w.out).glob(f'{jid}_music.*')))
T.A(me, op='edit', id=jid, i=1, shot=dict(line='小明：好'))
check('样片之后改了分镜：标成旧的', read_job(me, jid)['params']['animatic'].get('stale'))
q = T.A(me, op='quote', id=jid, tool='kling', resolution='1080p')
check('可灵收结束画面；报价含配音', q['ends'] == 1 and q['voice'], str(q))
check('Muse 不收结束画面', T.A(me, op='quote', id=jid, tool='muse', resolution='720p')['ends'] == 0)
k = T.A(me, op='make', id=jid, only=1, tool='muse', resolution='720p', expect=T.A(me, op='quote', id=jid, only=1, tool='muse', resolution='720p')['usd'])
check('单镜试拍另存一条，原来的不动', k['id'] != jid and len(k['tasks'][0]['segs']) == 1 and read_job(me, jid)['status'] == 'drawn')
T.drain(w); k = read_job(me, k['id']); t = k['tasks'][0]
check('试拍片做完，带配音', k['status'] == 'done' and t['cine'].get('voiced'), str(t.get('error')) + str(t.get('cine')))
nv = len(vid.full)
mk = T.A(me, op='make', id=jid, tool='kling', resolution='1080p', title=True, twos=True)
T.drain(w); j = read_job(me, jid); t = j['tasks'][0]
by_seg = [len(x['images']) for x in sorted(vid.full[nv:], key=lambda x: x['task']['seg'])]   # 动画也先试拍最难的一镜（2026-12-22），提交顺序会变
check('正片：结束画面交给可灵当末帧', by_seg == [2, 1, 1], str(by_seg))
check('正片带片名、配音、一拍二', j['status'] == 'done' and t['title'] and t['twos'] and t['cine'].get('voiced'), str(t.get('cine')))
check('动作提示词里写了说话的时间段（按分镜的 line_at，不再固定从 0.35 秒开始）', ai.direct_asks and bool(re.search(r'Speaking window: \d+\.\d-\d+\.\d s', ai.direct_asks[-1])), ai.direct_asks[-1][-300:] if ai.direct_asks else '')

# Mac 端自查网络和账号（真跑 health，网络请求换成假的）
import worker as W
class G:
    def __init__(self, code): self.status_code = code
calls = []
def fake_get(*a, **k):
    calls.append(a[0]); return G(CODE[0])
CODE = [403]; W.requests.get = fake_get; w.watch_health = True; w.health_at = 0; w.planner.ping = lambda: ''
check('心跳不再定时查 Compass、不猜 VPN（Shuning 12-22 定）', w.health() == {'ai': ''} and not calls, str(calls))
w.health_at = 0; w.planner.blocked = '个人 Anthropic 账号到了每月用量上限'
check('心跳里报：账号到上限', w.health()['ai'].startswith('个人'))
w.watch_health = False; w.planner.blocked = ''

# 真要用 Compass 的那一步开始前查（只读 GET，不花钱）；连不上就写在任务上，不提交、不扣费
w.check_compass = True
j2 = T.A(me, op='new', story='y', duration=15); T.drain(w); n0 = ai.img_calls; calls.clear()
T.A(me, op='draw', id=j2['id']); T.drain(w); j2 = read_job(me, j2['id'])
check('画图前连不上 Compass：一张没画、回到分镜这一步并说清楚', j2['status'] == 'planned' and '连不上 Compass' in (j2['error'] or '') and '没有扣费' in j2['error'] and ai.img_calls == n0 and len(calls) == 1, f"{j2['status']} {j2.get('error')} {ai.img_calls - n0}")
check('提示里不提 VPN', 'VPN' not in j2['error'])
CODE[0] = 200; T.A(me, op='draw', id=j2['id']); T.drain(w); j2 = read_job(me, j2['id'])
check('连上后重画：照常画完', j2['status'] == 'drawn' and ai.img_calls > n0 and all(f['status'] == 'done' for f in j2['params']['frames']), str(j2.get('error')))
CODE[0] = 403; nv = len(vid.full)
T.A(me, op='make', id=j2['id'], tool='kling', resolution='1080p'); T.drain(w); j2 = read_job(me, j2['id'])
check('生成前连不上 Compass：退回排队、没提交、页面写明在等什么', j2['status'] == 'queued' and len(vid.full) == nv and '还没提交' in (j2['error'] or ''), f"{j2['status']} {j2.get('error')} {len(vid.full) - nv}")
T.drain(w); check('2 分钟内不反复查', read_job(me, j2['id'])['status'] == 'queued' and not w.active)
CODE[0] = 200; w.wait_compass[j2['id']] = 0; T.drain(w); j2 = read_job(me, j2['id'])
check('连上后自动接着生成，提示去掉', j2['status'] in ('done', 'needs_fix') and len(vid.full) > nv and not (j2.get('error') or '').startswith('连不上'), f"{j2['status']} {j2.get('error')}")
check('Muse 我的账号、不配乐的照片视频不需要 Compass', not w.needs_compass({'params': {'sound': 'native'}, 'tasks': [{'tool': 'museapp'}]}, 'gen')
      and w.needs_compass({'params': {'mode': 'anime'}, 'tasks': [{'tool': 'museapp'}]}, 'gen') and w.needs_compass({'params': {}, 'tasks': [{'tool': 'kling'}]}, 'gen')
      and not w.needs_compass({'params': {}, 'tasks': []}, 'plan'))
w.check_compass = False

# 手机用的存储被停用（2026-12-19 真实发生：Vercel Blob store_suspended）：图照样画完、留在 Mac 上，提示说清楚
class Dead(Exception):
    response = type('R', (), {'status_code': 403, 'text': '<Error><Code>AccessDenied</Code></Error>'})()
real_put = blob.put
def bad_put(name, data, ct, ttl_days=None):
    if name.endswith('.jpg'):
        raise Dead('403 Client Error: Forbidden')
    return real_put(name, data, ct, ttl_days)
blob.put = bad_put; n0 = ai.img_calls
j = T.A(me, op='new', story='y', duration=15); T.drain(w); T.A(me, op='draw', id=j['id']); T.drain(w); j = read_job(me, j['id']); p = j['params']
check('存储停用：场景和每一镜照样画完，不算失败', j['status'] == 'drawn' and all(f['status'] == 'done' and f['v'] and f['v'][0]['url'] == '' and Path(f['v'][0]['local']).is_file() for f in p['frames']) and ai.img_calls > n0 + 1, str(j.get('error')))
check('存储停用：提示说图在 Mac 上、手机看不到，不说「没扣钱」', '传不到手机' in (j['error'] or '') and '没有扣' not in (j['error'] or ''), str(j.get('error')))
w.watch_health = True; w.health_at = time.time()
check('存储停用：手机顶部提示是存储问题', 'R2' in w.health().get('blob', '') and 'AccessDenied' not in w.health()['blob'])
w.watch_health = False; blob.put = real_put; w.blob_err = ''

# 页面顶部提示分得清三种情况
d = LocalDB(':memory:')
check('程序没开', '没有在运行' in worker_note(d))
d.q("INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES ('mac', ?, ?)", [time.time(), json.dumps({'net': True, 'ai': ''})]); check('一切正常没有提示', worker_note(d) == '')
d.q("UPDATE MyVideoWorker SET info=?", [json.dumps({'net': False, 'ai': ''})]); check('老心跳里的 net=False 也不再出「VPN 可能断了」', worker_note(d) == '')
d.q("UPDATE MyVideoWorker SET info=?", [json.dumps({'net': True, 'ai': '个人 Anthropic 账号到了每月用量上限'})]); check('AI 账号到上限：说清楚，不说成网络问题', '用量上限' in worker_note(d) and '网络' not in worker_note(d))
d.q("UPDATE MyVideoWorker SET info=?", [json.dumps({'net': True, 'ai': '', 'blob': '手机用的存储（Vercel Blob）被停用了，多半是超了免费额度'})]); check('存储停用：提示说手机暂时看不到、要去 Vercel 处理', 'Vercel' in worker_note(d) and '手机暂时看不到' in worker_note(d))
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

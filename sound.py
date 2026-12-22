"""动画的声音：角色配音（Gemini TTS，经 Compass）、卡通音效（本机合成，素材库「音效」文件夹里的同名音频优先）、和音乐混在一起。

每一镜一组 cue：dict(voice=[dict(f, at, dur, text)], sfx=[dict(f, at)])，at 是从这一镜开头算的秒数。
成片、动态样片、重做后重拼都在 finishing.finish_plain 里用同一组 cue，所以声音永远跟着切点走。
"""
import hashlib, math, re, tempfile, time
from pathlib import Path

import requests
from _anime import SFX, VOICES, speakers, spoken
from pipeline import _run, ffmpeg_bin, lufs, probe
from planner import PlanError, friendly_http

TTS_MODEL = 'gemini-2.5-pro-tts'
LEAD = .35          # 台词从镜头开始后多久说
R = 48000

# 音效：ffmpeg 的公式，(左右声道同一条公式, 秒数, 后期滤镜)
SYNTH = {
    '叮': ("0.5*sin(2*PI*1568*t)*exp(-5*t)+0.3*sin(2*PI*3136*t)*exp(-7*t)+0.12*sin(2*PI*4704*t)*exp(-9*t)", 1.1, ''),
    '啵': ("0.8*sin(2*PI*(300*t+2600*t*t))*exp(-28*t)", .22, ''),
    '嗖': ("(random(0)*2-1)*0.9*pow(sin(PI*t/0.42),2)", .42, 'bandpass=f=1800:width_type=o:w=1.6'),
    '咚': ("0.95*sin(2*PI*(48*t+4*(1-exp(-18*t))))*exp(-7*t)+0.2*(random(0)*2-1)*exp(-70*t)", .8, 'lowpass=f=900'),
    '弹簧': ("0.6*sin(2*PI*(210*t)+9*sin(2*PI*11*t)*exp(-3*t))*exp(-4*t)", .95, ''),
    '咔嚓': ("(random(0)*2-1)*0.9*(exp(-60*mod(t,0.085))*lt(t,0.34))*(0.6+0.4*sin(40*t))", .4, 'highpass=f=900,lowpass=f=7000'),
    '快门': ("(random(0)*2-1)*(exp(-160*t)+0.8*gte(t,0.09)*exp(-130*(t-0.09)))*0.8", .25, 'highpass=f=1500'),
    '踮脚': ("0.7*(sin(2*PI*196*mod(t,0.34))*exp(-13*mod(t,0.34))+0.35*sin(2*PI*392*mod(t,0.34))*exp(-18*mod(t,0.34)))", 1.02, ''),
    '悬疑': ("0.28*(sin(2*PI*110*t)+sin(2*PI*130.8*t)+sin(2*PI*155.6*t)+0.5*sin(2*PI*220*t))*(1-exp(-30*t))*exp(-1.9*t)", 1.8, 'lowpass=f=2600'),
}
assert set(SYNTH) == set(SFX)


def _level(path):
    """(平均, 峰值) dB。"""
    r = _run(['-i', str(path), '-af', 'volumedetect', '-f', 'null', '-'], timeout=60)
    g = lambda k: float((re.search(rf'{k}_volume: (-?[\d.]+) dB', r.stderr or '') or [0, '-30'])[1])
    return g('mean'), g('max')


def level(src, out, mean=-19, peak=-2):
    """短音频统一响度：平均到 mean，峰值不超过 peak；剪掉头尾静音。"""
    tmp = Path(out).with_suffix('.trim.wav')
    _run(['-y', '-i', str(src), '-af', 'silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse', '-ar', str(R), '-ac', '2', str(tmp)], timeout=60)
    m, p = _level(tmp); gain = min(mean - m, peak - p)
    _run(['-y', '-i', str(tmp), '-af', f'volume={gain:.2f}dB,afade=t=in:d=0.01', '-ar', str(R), '-ac', '2', str(out)], timeout=60); tmp.unlink(missing_ok=True)
    return Path(out)


class Sound:
    def __init__(self, base, token, library=None, post=requests.post, log=print, record=None, retry_s=5):
        self.base, self.token, self.library, self.post, self.log, self.record, self.retry_s = base, token, library, post, log, record or (lambda *a: None), retry_s

    def speak(self, text, voice, how='', tone=''):
        """一句台词 → 24k 单声道 PCM。"""
        ask = 'Read ONLY the line after "LINE:" aloud, in the language it is written in (Mandarin for Chinese). ' \
              f'Speaker: {how or VOICES[voice][1]}. Delivery: {tone or "natural, like a character in a family cartoon"}.\nLINE: {text}'
        body = {'contents': [{'role': 'user', 'parts': [{'text': ask}]}],
                'generationConfig': {'responseModalities': ['AUDIO'], 'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': VOICES[voice][0]}}}}}
        err = ''
        for i in range(3):
            if i:
                time.sleep(self.retry_s * i)
            try:
                r = self.post(f'{self.base}/models/{TTS_MODEL}:generateContent', headers={'Authorization': 'Bearer ' + self.token}, json=body, timeout=120)
            except requests.RequestException as e:
                err = f'连不上 Compass：{type(e).__name__}'; continue
            if r.status_code != 200:
                err = friendly_http(r.status_code, r.text)
                if r.status_code == 429 or r.status_code >= 500:
                    continue
                break
            d = r.json(); self.record('配音', TTS_MODEL, 0, 0, float((d.get('usageMetadata') or {}).get('priceCostUsd') or 0))
            import base64
            for x in ((d.get('candidates') or [{}])[0].get('content') or {}).get('parts') or []:
                if x.get('inlineData'):
                    b = base64.b64decode(x['inlineData']['data'])
                    if len(b) > 24000 * 2 * .2:
                        return b
            err = '没有返回声音'
        raise PlanError(f'配音没做成：{err}')

    def effect(self, name, d, ids):
        """音效文件：素材库里同名的优先，否则本机合成。"""
        aid = (ids or {}).get(name); out = Path(d) / f'sfx_{hashlib.md5((name + str(aid)).encode()).hexdigest()[:10]}.wav'
        if out.is_file():
            return out
        raw = out.with_suffix('.raw.wav')
        try:
            if aid and self.library:
                b, ext = self.library.audio(aid); src = out.with_suffix('.src.' + ext); src.write_bytes(b)
                _run(['-y', '-i', str(src), '-t', '6', str(raw)], timeout=60); src.unlink(missing_ok=True)
            else:
                f, dur, post = SYNTH[name]
                _run(['-y', '-f', 'lavfi', '-i', f"aevalsrc=exprs='{f}':s={R}:d={dur}", '-af', ','.join(x for x in (post, f'afade=t=out:st={dur * .8:.3f}:d={dur * .2:.3f}') if x), str(raw)], timeout=60)
            return level(raw, out, -24, -6)
        finally:
            raw.unlink(missing_ok=True)

    def line(self, s, c, text, d):
        """一个人念这一镜的台词 → 统一响度后的 wav（同一句、同一个声音只花一次钱）。"""
        key = hashlib.md5('|'.join((text, c['voice'], c.get('how') or '', s.get('tone') or '')).encode()).hexdigest()[:12]
        f = d / f'voice_{key}.wav'
        if not f.is_file():
            raw = d / f'voice_{key}.pcm'; raw.write_bytes(self.speak(text, c['voice'], c.get('how') or '', s.get('tone') or ''))
            wav = d / f'voice_{key}.raw.wav'; _run(['-y', '-f', 's16le', '-ar', '24000', '-ac', '1', '-i', str(raw), str(wav)], timeout=60)
            level(wav, f); raw.unlink(missing_ok=True); wav.unlink(missing_ok=True)
        return f

    def cues(self, sb, d, sfx_ids=None, secs=None, voice=True):
        """按分镜做好每镜的声音。返回 (cues, 出错说明列表)：某一句没配成不影响别的。
        台词时刻：分镜里有 line_at（从本镜开头算的秒数）就用它，没有回退 LEAD。同一镜几个人一起说（「全家：」）就按顺序一个接一个说；
        排不下才改成错开 STAGGER 秒的齐声。上一镜的台词说过了切点，这一镜的台词等它说完再开始。"""
        d = Path(d); d.mkdir(parents=True, exist_ok=True); out, errs = [], []
        cast = {c['name']: c for c in sb['cast']}
        spill = 0.0   # 上一镜的台词延续到这一镜开头之后多少秒
        for i, s in enumerate(sb['shots']):
            carry = spill; last = i == len(sb['shots']) - 1
            sec = float((secs or [x['sec'] for x in sb['shots']])[i]); q = dict(voice=[], sfx=[])
            text = spoken(s['line']); files = []
            for who in speakers(sb, s) if voice and text else []:
                try:
                    f = self.line(s, cast[who], text, d); files.append((f, probe_audio(f)))
                except Exception as e:
                    errs.append(f'第 {i + 1} 镜配音没做成：{str(e)[:80]}'); self.log('配音没做成', i + 1, str(e)[:160])
                    break
            if files:
                q['voice'] = self._layout(files, line_at(s, sec), sec, spill, text, last)
                end = max(x['at'] + x['dur'] for x in q['voice'])
                if end > sec + .05:
                    errs.append(over_note(i, end - sec, last))
                spill = max(0.0, end - sec)
            else:
                spill = max(0.0, spill - sec)
            talk = ([(0.0, carry)] if carry else []) + [(x['at'], x['at'] + x['dur']) for x in q['voice']]
            for x in s.get('sfx') or []:
                try:
                    q['sfx'].append(dict(f=str(self.effect(x['name'], d, sfx_ids)), at=sfx_at(float(x['at']), talk, sec)))
                except Exception as e:
                    errs.append(f'第 {i + 1} 镜音效「{x["name"]}」没做成'); self.log('音效没做成', i + 1, x['name'], str(e)[:160])
            out.append(q)
        return out, errs

    @staticmethod
    def _layout(files, at, sec, spill, text, last=False):
        """一镜里几个人的台词怎么排：[(文件, 秒数)] → [dict(f, at, dur)]。说不完最多加快到 MAX_SPEED 倍，再说不完就让它延续到下一镜；最后一镜没有下一镜，改成早点开始说。"""
        floor = spill + GAP if spill else 0.0
        at = max(at, floor)
        durs = [x[1] for x in files]
        seq = sum(durs) + GAP * (len(durs) - 1)
        if seq > sec - at - TAIL:   # 排不下先往前挪（最早到上一句说完），再考虑加快、延续到下一镜（2026-12-22：说到下一镜，字幕挂在别人的镜头上）
            at = max(floor, min(at, sec - TAIL - seq))
        room = max(.3, sec - at - TAIL)
        mode = 'seq' if len(durs) == 1 or seq <= room else 'chorus'
        need = seq if mode == 'seq' else max(durs) + STAGGER * (len(durs) - 1)
        sp = min(MAX_SPEED, need / room) if need > room else 1.0
        v, t = [], at
        for k, (f, dur) in enumerate(files):
            use = Path(f)
            if sp > 1.0:
                use = Path(f).with_name(Path(f).stem + f'_{round(sp * 100)}.wav')
                if not use.is_file():
                    _run(['-y', '-i', str(f), '-af', f'atempo={sp:.3f}', str(use)], timeout=60)
                dur = probe_audio(use)
            start = t if mode == 'seq' else at + k * STAGGER
            v.append(dict(f=str(use), at=round(start, 2), dur=round(dur, 2), text=text))
            t = start + dur + GAP
        late = max(x['at'] + x['dur'] for x in v) - sec
        if last and late > 0:
            back = min(late, v[0]['at'] - (spill + GAP if spill else 0.0))
            for x in v:
                x['at'] = round(x['at'] - max(0.0, back), 2)
        return v


GAP, TAIL, STAGGER, MAX_SPEED = .12, .25, .2, 1.15   # 两人接着说中间停 GAP 秒；说完到切点至少留 TAIL 秒；排不下时齐声错开 STAGGER 秒；最多加快 MAX_SPEED 倍（再快听着赶）


def line_at(s, sec):
    """这一镜台词从第几秒开始说：分镜里的 line_at（另一条线写的），没有或不合理就用 LEAD。"""
    try:
        v = float(s.get('line_at'))
    except (TypeError, ValueError):
        return LEAD
    return min(max(0.0, v), max(0.0, sec - .5)) if v == v else LEAD


def over_note(i, x, last=False):
    return f'第 {i + 1} 镜台词比镜头长 {x:.1f} 秒，' + ('超出的部分会被片尾截掉' if last else '会延续到下一镜')


def sfx_at(at, talk, sec):
    """音效落在说话的时间段里：往后挪到说完（不分析画面，不花钱）；挪了就出镜头的，留在原处。两句之间不到 0.3 秒的缝也算在说话。"""
    at = min(max(0.0, at), max(0.0, sec - .1)); end = None
    for a, b in sorted(talk):
        if a - .05 <= at < b or (end is not None and a < end + .3):
            end = max(end or 0.0, b)
    return round(end + .05 if end is not None and end + .05 <= sec - .1 else at, 2)


def settle(cues, edges):
    """配音是出片前按计划秒数排的，真正的镜头会短一点（剪了段尾停帧、模型给的长度有出入）。按实际切点再理一遍：
    上一句没说完，下一句顺延；说过这一镜的切点就往前挪；音效重新让开台词。返回 (新 cues, [(第几镜, 超出秒数)])，不改传进来的。"""
    out, over, busy = [], [], 0.0   # busy：上一句在成片里说到第几秒
    for i, (q, a, b) in enumerate(zip(cues, edges, edges[1:])):
        v = [dict(x) for x in q['voice']]; carry = max(0.0, busy - a)
        if v:
            first = min(x['at'] for x in v); low = carry + GAP if carry else 0.0
            shift = max(0.0, low - first)
            # 说过了真正的切点就往前挪（最早到上一句说完）：最后一镜不能超出片尾；别的镜头说完到切点留 TAIL 秒，免得字幕挂到下一镜
            late = max(x['at'] + x['dur'] for x in v) + shift - (b - a) + (0 if i == len(cues) - 1 else TAIL)
            if late > 0:
                shift -= min(late, max(0.0, first + shift - low))
            for x in v:
                x['at'] = round(x['at'] + shift, 2)
            busy = a + max(x['at'] + x['dur'] for x in v)
            if busy - b > .05:
                over.append((i, busy - b))
        talk = ([(0.0, carry)] if carry else []) + [(x['at'], x['at'] + x['dur']) for x in v]
        out.append(dict(q, voice=v, sfx=[dict(x, at=sfx_at(float(x['at']), talk, b - a)) for x in q['sfx']]))
    return out, over


def probe_audio(f):
    r = _run(['-i', str(f), '-f', 'null', '-'], timeout=60)
    m = re.findall(r'time=(\d+):(\d+):([\d.]+)', r.stderr or '')
    if not m:
        raise ValueError('读不出音频长度')
    h, a, b = m[-1]; return int(h) * 3600 + int(a) * 60 + float(b)


def bus(items, dur, out):
    """[(文件, 开始秒)] 叠成一条和成片一样长的音轨。"""
    args, fl = [], []
    for i, (f, at) in enumerate(items):
        args += ['-i', str(f)]; fl.append(f'[{i}:a]aresample={R},aformat=channel_layouts=stereo,adelay={round(at * 1000)}:all=1[a{i}]')
    fl.append(''.join(f'[a{i}]' for i in range(len(items))) + f'amix=inputs={len(items)}:normalize=0:duration=longest,apad=whole_dur={dur:.3f},atrim=0:{dur:.3f}[o]')
    _run(['-y', *args, '-filter_complex', ';'.join(fl), '-map', '[o]', '-ar', str(R), '-ac', '2', str(out)], timeout=300)
    return out


VOICE_LUFS, BED_LU, DUCK_DB, FINAL_LUFS = -16, -8, -6, -14   # 混音时台词 -16；音乐比台词低 8；说话时再让开 6（以前 10，环境声跟着没了）；最后台词拉到 -14（手机标准）
# 说话时背景里「人声频段」再多让开：Muse 的原声在说话那几秒会自己生成一段人声（2026-12-22 频谱看到），和配音抢同一个频段，
# 整体只让 6 dB 时 Shuning 听不清。只压 300–3500 Hz，低音（浪声、脚步）和高音保持只让 6 dB，环境声不会整个没了。
VOICE_BAND, DUCK_BAND_DB = (300, 3500), -18


def duck_expr(wins, depth_db=DUCK_DB, up=.15, down=.35):
    """说话的时间段 [(开始, 结束)] → 音乐音量表达式：每段前 up 秒开始降，后 down 秒回来。"""
    g = 10 ** (depth_db / 20)
    if not wins:
        return '1'
    ramp = lambda a, b: f"min(clip((t-{a - up:.3f})/{up},0,1),clip(({b + down:.3f}-t)/{down},0,1))"
    m = ramp(*wins[0])
    for a, b in wins[1:]:
        m = f'max({m},{ramp(a, b)})'
    return f'1-{1 - g:.4f}*{m}'


def mix(program, cues, edges, dur, out, td):
    """program：成片原来的声音（音乐 + 环境声），没有就是 None。
    台词统一到 -16 LUFS 并加一点清晰度；音乐压在台词下面 8 LU，说话时按台词的确切时间再让开 6 dB，人声频段让开 18 dB；最后台词定在 -14 LUFS，峰值限制在约 -2 dB。
    2026-12-19《饼干失踪案》样片实测：原来台词只比音乐高 2–5 LU、整片 -19.5 LUFS，手机上听不清。没有任何声音返回 None。"""
    v = [(x['f'], a + x['at'], a + x['at'] + x.get('dur', 1.5)) for q, a in zip(cues, edges) for x in q['voice'] if Path(x['f']).is_file()]
    s = [(x['f'], a + x['at']) for q, a in zip(cues, edges) for x in q['sfx'] if Path(x['f']).is_file()]
    if not v and not s:
        return None
    td = Path(td); args, fl, lay = [], [], []; n = 0
    if program:
        p_l = lufs(program)
        gain = (VOICE_LUFS + BED_LU - p_l) if p_l is not None else 0
        args += ['-i', str(program)]
        w = [(a, b) for _, a, b in v]; lo, hi = VOICE_BAND
        if w:   # 分三段：人声频段让开 DUCK_BAND_DB，低、高两段只让开 DUCK_DB
            fl.append(f"[0:a]aresample={R},aformat=channel_layouts=stereo,volume={gain:.2f}dB,acrossover=split={lo} {hi}:order=4th[pl][pm][ph];"
                      f"[pl]volume='{duck_expr(w)}':eval=frame[ql];[pm]volume='{duck_expr(w, DUCK_BAND_DB)}':eval=frame[qm];[ph]volume='{duck_expr(w)}':eval=frame[qh];"
                      f"[ql][qm][qh]amix=inputs=3:normalize=0[p]")
        else:
            fl.append(f"[0:a]aresample={R},aformat=channel_layouts=stereo,volume={gain:.2f}dB[p]")
        lay = ['[p]']; n = 1
    if v:
        bus([(f, a) for f, a, _ in v], dur, td / 'v0.wav')   # 先做清晰度处理再量响度：压缩会让声音变小，量在前面就会偏小（2026-12-19 实测差了 5 LU）
        _run(['-y', '-i', str(td / 'v0.wav'), '-af', 'highpass=f=90,equalizer=f=3000:t=q:w=1.2:g=3,acompressor=threshold=0.1:ratio=3:attack=5:release=120', str(td / 'v.wav')], timeout=300)
        v_l = lufs(td / 'v.wav') or VOICE_LUFS
        args += ['-i', str(td / 'v.wav')]
        fl.append(f'[{n}:a]volume={VOICE_LUFS - v_l:.2f}dB[v]'); lay.append('[v]'); n += 1
    if s:
        bus(s, dur, td / 's.wav'); args += ['-i', str(td / 's.wav')]; fl.append(f'[{n}:a]anull[s]'); lay.append('[s]')
    raw = td / 'raw.wav'
    fl.append(''.join(lay) + f'amix=inputs={len(lay)}:normalize=0:duration=longest,apad=whole_dur={dur:.3f},atrim=0:{dur:.3f}[o]')
    _run(['-y', *args, '-filter_complex', ';'.join(fl), '-map', '[o]', '-ar', str(R), '-ac', '2', str(raw)], timeout=600)
    # 有台词：按台词定响度（台词 -14，音乐跟着在它下面）；只有音效：按整片定。线性增益 + 峰值限制，不改变台词和音乐之间的比例
    up = FINAL_LUFS - VOICE_LUFS if v else FINAL_LUFS - (lufs(raw) or FINAL_LUFS)
    _run(['-y', '-i', str(raw), '-af', f'volume={up:.2f}dB,alimiter=limit=0.8:attack=3:release=60:level=0', '-ar', str(R), '-ac', '2', str(out)], timeout=600)
    return out

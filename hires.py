"""成片变清晰的 Mac 端（worker 在单段重做之后调用）。原来的成片不动，高清版另存一条，记在 t['hd'] 里。

- up 放大：整条成片交给画质增强模型，画面和动作不变；声音用原成片的。
- final 正式出片：每段用自己的 Seedance 480p 草稿编号出 1080p / 4K，再拼接、配上原来的音乐。
防扣费规则和生成一样：提交前写 submitting；拿到编号立刻写回；提交失败不重试，后面的段也不再提交；重启后没有编号的标 unknown。
"""
import time
from pathlib import Path

from pipeline import _run, cut_seams, keeps_sound, probe, stitch

UP_TIMEOUT_S = 4 * 3600   # 专业放大很慢：2 秒的片子实测 3 分钟
OPEN = ('queued', 'running')


def run(r, job, save):
    """r 是 segredo.Redo，共用它的提交、查询、下载、发布。"""
    for t in job['tasks']:
        for h in t.get('hd') or []:
            if h['status'] in OPEN:
                _one(r, job, t, h, save)
                h['usd'] = round(sum(float(p.get('usd') or 0) for p in h['parts']), 4)
                t['usd_hd'] = round(sum(float(x.get('usd') or 0) for x in t['hd']), 4)
                save()


def _one(r, job, t, h, save):
    name = f'{job["id"]}_{t["tool"]}_{t.get("n", 1)}_hd{h["i"] + 1}'
    src = Path(t.get('local') or '/nonexistent')
    if h['kind'] == 'up' and not src.is_file():
        h.update(status='failed', error='成片文件已经不在 Mac 上了；没有提交、没有扣费'); return
    h['status'] = 'running'; save()
    for i, p in enumerate(h['parts']):
        if p['status'] == 'submitting' and not p.get('task_id'):
            p.update(status='unknown', error='提交途中 Mac 程序中断，是否已建任务未知；为防重复扣费不再重提')
        if p['status'] == 'queued' and not any(x['status'] in ('failed', 'unknown') for x in h['parts']):
            _submit(r, t, h, i, p, src, save)
    for i, p in enumerate(h['parts']):
        if p['status'] == 'running':
            r._wait(p, r.out / f'{name}_seg{i + 1}.mp4', save, timeout=UP_TIMEOUT_S if h['kind'] == 'up' else 5400); save()
    bad = next((p for p in h['parts'] if p['status'] != 'done'), None)
    if bad:
        bad = next((p for p in h['parts'] if p['status'] in ('failed', 'unknown')), bad)
        paid = sum(p['status'] == 'done' for p in h['parts'])
        h.update(status='unknown' if bad['status'] == 'unknown' else 'failed',
                 error=(bad.get('error') or '没做成') + (f'（已做好的 {paid} 段已计费，文件在 Mac 上）' if paid else '')); return
    out = r.out / f'{name}.mp4'; tmp = out.with_name(name + '_tmp.mp4'); tmp2 = out.with_name(name + '_tmp2.mp4')
    try:
        files = [p['local'] for p in h['parts']]
        if h['kind'] == 'up':
            sound = probe(src)['audio']   # 声音一律用原成片的，不依赖增强模型保不保留
            _run(['-i', files[0], *(['-i', str(src), '-map', '0:v', '-map', '1:a'] if sound else ['-map', '0:v', '-an']),
                  '-c', 'copy', '-movflags', '+faststart', str(tmp)])
        else:
            ct = []; stitch(files, tmp, audio=keeps_sound(t), cuts=cut_seams(t['segs']), times=ct, smooth='trim' if t.get('anime') else True, lossless=bool(t.get('cine')))
            if t.get('music') == 'ok':
                r.add_music(job, t, tmp, tmp2)
            if t.get('cine'):   # 原片做过电影化后期，高清版也做（放大版是拿做过后期的成片放的，不再做）
                from finishing import finish_inplace
                finish_inplace(tmp, t.get('scope'), r.log, ct, t)
        tmp.replace(out)
        info = probe(out)
        h.update(url=r.publish(dict(t), out, None), local=str(out), size=f'{info["w"]}×{info["h"]}', status='done', finished_at=time.time(), error=None)
        for f in files:
            Path(f).unlink(missing_ok=True)
    except Exception as e:
        h.update(status='failed', error=f'高清画面已经做好并计费，但合成或上传出错：{str(e)[:160]}（文件在 Mac 的 outputs 里）')
        r.log('高清版合成失败', job['id'], str(e)[:200])
    finally:
        tmp.unlink(missing_ok=True); tmp2.unlink(missing_ok=True)


def _submit(r, t, h, i, p, src, save):
    task = dict(tool=p['tool'], name=t['name'], n=t.get('n', 1), seg=i, ratio=t.get('ratio'), resolution=h['res'], audio=False)
    if h['kind'] == 'up':
        try:
            url = r.share(src.read_bytes()) if r.share else ''
            if not str(url).startswith('https://'):
                if url and r.unshare:
                    r.unshare(url)
                raise ValueError('没有配置云端临时存储，不能把成片交给放大模型')
        except Exception as e:
            p.update(status='failed', error=f'准备时出错，没有提交、没有扣费：{str(e)[:160]}'); return
        p['ref_url'] = url; task.update(ref_video=url, tier=h['tier'])
    else:
        task['draft_id'] = p['draft_id']
    p['status'] = 'submitting'; save()   # 先写库再提交
    try:
        tid, err, _ = r.submit(r.base, r.token, task, '', None, [])
    except Exception as e:
        p.update(status='unknown', error=f'提交时网络出错，是否已建任务未知：{type(e).__name__}'); save(); return
    if tid:
        p.update(status='running', task_id=tid, submitted_at=time.time())
    else:
        p.update(status='failed', error=err); r._drop_ref(p)
    save()

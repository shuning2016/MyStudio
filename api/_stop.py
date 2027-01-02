"""停止一个正在处理的任务（2026-12-23）。Vercel 和本机页面共用，只改数据库，立刻生效：Mac 离线、或正卡在某一步也停得下来。

怎么保证停得住：每停一次 stops 加 1。Mac 取到任务时记下当时的 stops，之后每次写进度都带着它；对不上就写不进去，
那条线程随即退出（worker.Stopped）。提交每一段之前必须先写库成功，所以停止之后不会再提交新的段。
停到哪一步：
- 写分镜 → 没写成（可以重写）；只是重写文字的 → 回到原来的分镜
- 画分镜图 → 画好的留着，回到看图；一张都没有就回到分镜
- 生成视频、一段都没提交 → 回到确认那一步，可以换模型再来，不扣费
- 生成视频、已经提交过 → 不再等、不再提交；已经交给付费模型的取消不了，照常计费（写清楚是哪几段）；已经拍好的几段拼起来给他看（t['partial']）
- 重做 → 已经重做好的段换进成片、重新拼一次（2027-01-02：以前停下来就不拼了，做好的三段白做）；一段都没好就原来的成片不动
- 画定妆图 → 回到分镜，画好的都留着
"""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(__file__))
from _core import TOOLS  # noqa: E402
import _qc  # noqa: E402

FINAL = ('done', 'failed', 'unknown', 'error', 'timeout')
SENT = ('submitting', 'running')
FINISHING = ('stitching', 'mixing', 'scoring')
MUSE = 'museapp'


def ensure(db):
    """加 stops 列（已有就跳过）。"""
    try:
        db.q('ALTER TABLE MyVideoJob ADD COLUMN stops INTEGER', [])
    except Exception as e:
        if 'duplicate column' not in str(e).lower():
            raise


def _free(tool):
    return bool(TOOLS.get(tool, {}).get('account'))


def _nums(xs):
    return '、'.join(str(x + 1) for x in xs)


def _end_sent(x, tool):
    """一个已经提交的段 / 版本：不再等。自己的 Muse 账号能撤回；付费模型撤不回，任务号留着可核对。"""
    if _free(tool):
        x.update(status='failed', error='已停止')
    else:
        x.update(status='unknown', error='已停止等待：这一段已经交给模型，取消不了，会照常计费')


def _stop_task(t):
    segs = t.get('segs') or []; tool = t.get('tool')
    sent = [i for i, s in enumerate(segs) if s['status'] in SENT]
    done = [i for i, s in enumerate(segs) if s['status'] == 'done']
    left = [i for i, s in enumerate(segs) if s['status'] in ('queued', 'held')]
    for i in sent:
        _end_sent(segs[i], tool)
    for i in left:
        segs[i]['status'] = 'skipped'
    msg = ['已停止']
    if sent and not _free(tool):
        msg.append(f'第 {_nums(sent)} 段已经交给模型，取消不了，会照常计费')
    if done:
        msg.append(f'第 {_nums(done)} 段已经拍好，拼成一条给你看')
        t['partial'] = dict(state='queued', segs=done)
    if left:
        msg.append(f'第 {_nums(left)} 段没提交，不扣费')
    t.update(status='failed', stopped=True, error='。'.join(msg))
    t.pop('reviewing', None); t.pop('warn_retry', None)


def _stop_gen(p, tasks):
    """返回 (新状态, tasks, error)。"""
    segs = [s for t in tasks for s in t.get('segs') or []]
    if not any(s.get('task_id') or s['status'] not in ('queued', 'held') for s in segs) and all(t['status'] not in FINAL for t in tasks):
        note = '已停止，视频没有提交、没有扣费。可以改一改或换个模型再来'
        if p.get('mode') == 'anime' and p.get('frames'):
            return 'drawn', [], note
        if p.get('storyboard'):
            return 'planned', [], note
    fin = [t for t in tasks if t['status'] in FINISHING or (t['status'] not in FINAL and t.get('segs') and all(s['status'] == 'done' for s in t['segs']))]
    rest = [t for t in tasks if t['status'] not in FINAL and t not in fin]
    if fin and not rest:
        raise PermissionError('视频已经拍完，正在拼接和配乐，马上就好；不满意可以做完再删')
    for t in rest:
        _stop_task(t)
    for t in tasks:
        t.pop('reviewing', None)
    if fin:   # 几个模型一起做：拍完的那条照样拼完给你，只停没拍完的
        return 'queued', tasks, None
    if any((t.get('partial') or {}).get('state') == 'queued' for t in tasks):   # Mac 把拍好的几段拼起来，之后整单还是「已停止」
        return 'redo_queued', tasks, None
    return _qc.job_status(tasks), tasks, None


def _stop_draw(p):
    if p.get('mode') != 'anime':   # 定妆图
        ((p.get('storyboard') or {}).get('hero') or {}).update(want=None)
        return 'planned'
    fs = list(p.get('frames') or []) + list((p.get('plates') or {}).values()) + list((p.get('ends') or {}).values())
    for f in fs:
        if f.get('status') in ('todo', 'drawing'):
            f.update(status='done' if f.get('v') else 'failed', error=None if f.get('v') else '已停止，没画')
    p.pop('want', None)
    return 'drawn' if any(f.get('v') for f in fs) else 'planned'


def _stop_redo(tasks):
    again = False
    for t in tasks:
        cut = False
        for seg in t.get('segs') or []:
            for tk in seg.get('takes') or []:
                if tk['status'] == 'queued':
                    tk.update(status='failed', error='已停止，没有提交、没有扣费'); cut = True
                elif tk['status'] in SENT:
                    _end_sent(tk, tk.get('tool') or t.get('tool')); cut = True
        for h in t.get('hd') or []:
            if h['status'] in ('queued', 'running'):
                sent = any(x.get('task_id') or x['status'] == 'submitting' for x in h.get('parts') or [])
                h.update(status='unknown' if sent else 'failed', error='已停止：已经提交的部分会照常计费' if sent else '已停止，没有提交、没有扣费'); cut = True
        if (t.get('fix') or {}).get('status') in ('queued', 'writing'):
            t['fix'].update(status='failed', error='已停止'); cut = True
        if t.get('restitch') and cut:      # 已经重做好的段：接着拼进成片，不白做
            again = True
        elif t.get('restitch'):            # 正在拼的时候又点停止：这次真的停，页面上可以点「重试拼接」
            t['restitch'] = False; t['redo_error'] = '还没拼好就停了：重做好的片段都在，点「重试拼接」就能换进成片'
        if (t.get('partial') or {}).get('state') == 'queued':
            t['partial'].update(state='failed', error='你停止了拼接')
        for k in ('music_add', 'reviewing'):
            t.pop(k, None)
    return 'redo_queued' if again else _qc.job_status(tasks)


def muse_ids(tasks):
    """还没做完的 Muse 任务号（撤回用）。"""
    out = []
    for t in tasks:
        for s in t.get('segs') or []:
            for x in [s, *(s.get('takes') or [])]:
                if x.get('status') in SENT and str(x.get('task_id') or '').startswith('mu-'):
                    out.append(x['task_id'])
    return out


def cancel_muse(db, ids):
    """Muse 还没取的不再给它；已经在做的，交回来也不要。"""
    now = time.time()
    for rid in ids:
        try:
            db.q("UPDATE MyVideoMuse SET status='failed', error='stopped by user', updated=? WHERE id=? AND status IN ('waiting','working')", [now, rid])
        except PermissionError:
            raise
        except Exception:
            pass   # 本机页面的库里没有这张表：由 Mac 上的线程退出时撤回


def stop_job(db, jid):
    jid = str(jid or '')
    for _ in range(6):   # Mac 正好在写进度时重读一次再停
        rows, _n = db.q('SELECT status, params, tasks, updated FROM MyVideoJob WHERE id=?', [jid])
        if not rows:
            raise LookupError('找不到这个视频')
        r = rows[0]; st = r['status']; p, tasks = json.loads(r['params']), json.loads(r['tasks']); err = None
        ids = muse_ids(tasks)
        if st in ('plan_queued', 'planning'):
            if p.pop('rewrite', None) and p.get('storyboard'):
                new, err = 'planned', '已停止重写，下面还是原来的分镜'
            else:
                new, err = 'plan_failed', '你点了停止'
        elif st in ('draw_queued', 'drawing'):
            new, err = _stop_draw(p), '已停止画图，画好的都留着'
        elif st in ('queued', 'claimed', 'running'):
            new, tasks, err = _stop_gen(p, tasks)
        elif st in ('redo_queued', 'redoing'):
            new = _stop_redo(tasks)
        else:
            raise PermissionError('这个视频现在没有在处理，不用停')
        _, n = db.q('UPDATE MyVideoJob SET status=?, params=?, tasks=?, error=?, updated=?, stops=COALESCE(stops,0)+1 WHERE id=? AND status=? AND updated=?',
                    [new, json.dumps(p, ensure_ascii=False), json.dumps(tasks, ensure_ascii=False), err, time.time(), jid, st, float(r['updated'])])
        if n == 1:
            cancel_muse(db, ids)
            return {'id': jid, 'status': new}
    raise PermissionError('刚刚有变化，请再点一次停止')

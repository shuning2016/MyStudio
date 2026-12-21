"""Muse 连接器实测：建测试任务、记叫醒邮件发出时间、按时间线看各阶段耗时。
用法（在 MyStudio 目录下）：
  python3 scripts/muse_test.py new [--sim-limit] [--ways put,parts,mac] [--image 图.jpg] [--seconds 5]
      建一个测试任务，打印任务号和叫醒邮件的标题、正文（Shuning 从已验证的 Gmail 手动发；本脚本不发信）
  python3 scripts/muse_test.py woke <任务号> [HH:MM[:SS]]   记下叫醒邮件发出时间（不写就是现在；按新加坡时间）
  python3 scripts/muse_test.py status <任务号>               时间线 + 各段耗时 + 三条回传路的校验结果
  python3 scripts/muse_test.py list                          最近的测试任务
  python3 scripts/muse_test.py clean <任务号>                删掉这一行和它在 R2 上的测试文件（只动测试任务）
"""
import argparse, datetime, json, os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'api'))
import _museapp as M   # noqa: E402
SG = datetime.timezone(datetime.timedelta(hours=8))
PROMPT = 'Gentle waves roll onto an empty beach at sunset. Slow, steady camera push-in. Calm, natural light. No people, no text.'


def _env():
    env = {}
    for f in (ROOT / '.env.local',):
        if f.exists():
            for l in f.read_text().splitlines():
                if '=' in l and not l.lstrip().startswith('#'):
                    k, v = l.split('=', 1); env.setdefault(k.strip(), v.strip().strip('"\''))
    t = env.get('FUOFUO_ENV_FILE')
    if t and Path(t).exists():
        for l in Path(t).read_text().splitlines():
            if l.startswith(('TURSO_DATABASE_URL=', 'TURSO_AUTH_TOKEN=')):
                k, v = l.split('=', 1); env[k] = v.strip().strip('"\'')
    return env


def _conn():
    from _mvqueue import turso_from_env, store_from_env
    env = _env()
    db, r2 = turso_from_env(env), store_from_env(env)
    if not (db and r2):
        sys.exit('缺少 Turso / R2 配置')
    return db, r2, env


def hm(t):
    return datetime.datetime.fromtimestamp(t, SG).strftime('%H:%M:%S') if t else '—'


def dur(a, b):
    if a is None or b is None:
        return '—'
    s = b - a
    return f'{s:.0f} 秒' if abs(s) < 120 else f'{s / 60:.1f} 分钟'


def first(ev, what, **kw):
    for e in ev:
        if e['what'] == what and all(e.get(k) == v for k, v in kw.items()):
            return e['t']
    return None


def cmd_new(a):
    db, r2, env = _conn()
    ways = [w for w in a.ways.split(',') if w] if a.ways else list(M.TEST_WAYS)
    bad = [w for w in ways if w not in M.WAYS]
    if bad:
        sys.exit('不认识的回传方式：' + ','.join(bad))
    imgs = [Path(a.image).read_bytes()] if a.image else []
    br = M.Bridge(db, r2)
    rid, err, ratio = br.submit('', '', dict(tool=M.TOOL, name='Muse 实测', seg=0, duration=a.seconds, ratio='16:9', label='Muse 实测' + ('（模拟额度用完）' if a.sim_limit else '')),
                                PROMPT, '16:9', imgs, test=dict(ways=ways, sim_limit=bool(a.sim_limit)))
    if err:
        sys.exit(err)
    mail = M.mail_cfg(db).get('mail') or env.get('MUSE_MAIL') or '（.env.local 里的 MUSE_MAIL）'
    print(f'任务号：{rid}\n回传方式：{", ".join(ways)}' + ('\n模拟额度：第一次来取时当作额度用完，10 分钟后恢复' if a.sim_limit else ''))
    print(f'\n—— 叫醒邮件（从已验证的 Gmail 发）——\n收件人：{mail}\n标题：{M.WAKE_SUBJECT}\n正文：\n任务号：{rid}\n'
          '请调用 MyStudio 连接器的 nextJob（GET /api/museapp?op=next），按返回的 instructions 完成。这个任务号已经做过的，不要重新生成。')
    print(f'\n发出后运行：python3 scripts/muse_test.py woke {rid} HH:MM:SS')


def cmd_woke(a):
    db, _, _ = _conn()
    if a.at:
        h = [int(x) for x in a.at.split(':')] + [0]
        now = datetime.datetime.now(SG)
        t = now.replace(hour=h[0], minute=h[1], second=h[2], microsecond=0).timestamp()
    else:
        t = time.time()
    n = len(db.q(f'SELECT id FROM {M.TABLE} WHERE id=?', [a.id])[0])
    if not n:
        sys.exit('找不到这个任务号')
    M.log(db, a.id, 'wake_sent', at=t, by='Shuning 手动')
    print(f'记下：叫醒邮件 {hm(t)} 发出')


def cmd_status(a):
    db, _, _ = _conn()
    r = M._row(db, a.id)
    if not r:
        sys.exit('找不到这个任务号')
    ev = sorted(r['events'], key=lambda e: e['t'])
    print(f'{r["id"]}  状态={r["status"]}  测试={bool(r.get("test"))}  取过 {r.get("tries") or 0} 次  {r.get("label") or ""}')
    print('\n时间线（新加坡时间）')
    t0 = ev[0]['t'] if ev else None
    for e in ev:
        extra = {k: v for k, v in e.items() if k not in ('t', 'what')}
        print(f'  {hm(e["t"])}  +{dur(t0, e["t"]):>10}  {e["what"]:<14} {json.dumps(extra, ensure_ascii=False) if extra else ""}')
    sub, wake = first(ev, 'submitted'), first(ev, 'wake_sent')
    claims = [e['t'] for e in ev if e['what'] == 'claimed']
    claim_after_wake = next((t for t in claims if wake and t >= wake), None)
    gen_a = first(ev, 'generating') or (claims[-1] if claims else None)
    gen_b = first(ev, 'generated')
    print('\n关键耗时')
    rows = [('叫醒延迟（邮件发出 → Muse 取任务）', dur(wake, claim_after_wake)),
            ('提交 → 第一次取任务', dur(sub, claims[0] if claims else None)),
            ('生成（开始 → 生成完）', dur(gen_a, gen_b)),
            ('提交 → 页面可播放', dur(sub, first(ev, 'playable')))]
    for k, v in rows:
        print(f'  {k:<28} {v}')
    if any(e['what'] in ('sim_limit', 'limit') for e in ev):
        lim = next(e for e in ev if e['what'] in ('sim_limit', 'limit'))
        back = lim.get('back_at'); again = next((t for t in claims if back and t >= back), None)
        print(f'  额度：{lim["what"]} {hm(lim["t"])}，恢复 {hm(back)}，恢复后取到 {hm(again)}（恢复 → 取到 {dur(back, again)}）；同一任务号生成次数 = {sum(1 for e in ev if e["what"] == "generating")}')
    print('\n三条回传路')
    for w in r['flags'].get('ways') or M.WAYS:
        d = r['deliveries'].get(w)
        if not d:
            st = first(ev, 'upload_start', way=w)
            print(f'  {w:<6} 没交回' + (f'（{hm(st)} 开始上传，卡在上传）' if st else ''))
            continue
        if d.get('failed'):
            print(f'  {w:<6} Muse 报失败：{d["failed"]}'); continue
        v = d.get('verified') or {}
        st, done = first(ev, 'upload_start', way=w), first(ev, 'delivered', way=w)
        print(f'  {w:<6} 上传 {dur(st, done)}（{hm(st)}→{hm(done)}）  Muse 报 {d.get("size")} 字节 sha={str(d.get("sha256") or "")[:12]}  '
              + (f'Mac 校验 {"✅" if v.get("ok") else "❌"} {v.get("size")} 字节 sha={str(v.get("sha256"))[:12]} 一致={v.get("matches_reported")} 下载 {v.get("ms")} ms'
                 + (f' 错误={v.get("error")}' if v.get('error') else '') if v else 'Mac 还没校验（等收件夹或下一轮）'))


def cmd_list(a):
    db, _, _ = _conn()
    rows, _ = db.q(f'SELECT id, status, created, label FROM {M.TABLE} WHERE test=1 ORDER BY created DESC LIMIT 20', [])
    for r in rows:
        print(f'{r["id"]}  {hm(float(r["created"]))}  {r["status"]:<8} {r.get("label") or ""}')


def cmd_clean(a):
    db, r2, _ = _conn()
    r = M._row(db, a.id)
    if not r or not r.get('test'):
        sys.exit('只清理测试任务')
    keys = [k for k in [r.get('result_key')] + [M.part_key(a.id, n) for n in range(1, int((r['deliveries'].get('parts') or {}).get('parts') or 0) + 1)] if k]
    urls = [M.public_of(r2, k) for k in keys] + [d['verified']['url'] for d in r['deliveries'].values() if (d.get('verified') or {}).get('url')]
    r2.delete(urls)
    db.q(f'DELETE FROM {M.TABLE} WHERE id=?', [a.id])
    print(f'删掉 {a.id} 和 {len(urls)} 个 R2 文件')


if __name__ == '__main__':
    p = argparse.ArgumentParser(); s = p.add_subparsers(dest='cmd', required=True)
    n = s.add_parser('new'); n.add_argument('--sim-limit', action='store_true'); n.add_argument('--ways', default=''); n.add_argument('--image'); n.add_argument('--seconds', type=int, default=5)
    w = s.add_parser('woke'); w.add_argument('id'); w.add_argument('at', nargs='?')
    for c in ('status', 'clean'):
        s.add_parser(c).add_argument('id')
    s.add_parser('list')
    a = p.parse_args()
    {'new': cmd_new, 'woke': cmd_woke, 'status': cmd_status, 'list': cmd_list, 'clean': cmd_clean}[a.cmd](a)

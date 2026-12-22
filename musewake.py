"""自动发叫醒邮件给 Muse（Mac 端，server.py 的 Muse 巡查线程每 15 秒调一次）。

Shuning 2026-12-22 定：发给 Muse 的叫醒邮件可以自动发；其他任何邮件都没有批准自动发，发之前必须经他授权。
所以这里只认一个收件人（.env.local 的 MUSE_MAIL，必须是 @muse.ai），标题和正文固定，只带任务号；别的收件人一律拒发。
发信用 Shuning 个人 Gmail（Muse Mail 里验证过的地址，发过去才算他本人的指令）：.env.local 写 MUSE_SENDER（Gmail 地址）
和 MUSE_SENDER_PASSWORD（Gmail「应用专用密码」）。三项缺一项就不自动发，页面上的「发叫醒邮件」按钮照常可用。

什么时候发：
  - 有一段排好了、可以做（刚提交，或额度恢复了），而它从可以做起还没发过叫醒 → 发一封
  - Muse 半小时没响应 → 再发一封（同一段最多每 30 分钟一封）
  - Muse 取走 10 分钟没开始 → 放回队里，马上再发一封
  - 总量保护：两封之间至少 2 分钟，每小时最多 15 封（2026-12-22 从 6 封加上来：一镜接一镜做，每镜都要叫一次，6 封不够，干等过 31 分钟）
"""
import smtplib, ssl, time
from email.message import EmailMessage

import _museapp as M

GAP_S = 120
PER_HOUR = 15
RESEND_S = 1800


def wake_body(rid):
    return (f'任务号：{rid}\n' if rid else '') + '请调用 MyStudio 连接器的 nextJob（GET /api/museapp?op=next），按返回的 instructions 完成。这个任务号已经做过的，不要重新生成。'


def recipient_ok(to):
    return isinstance(to, str) and to.count('@') == 1 and to.lower().endswith('@muse.ai') and len(to) < 120


def smtp_send(sender, password, to, subject, body):
    """只发给 Muse Mail。收件人不对直接拒绝（别的邮件要 Shuning 授权，不在这里发）。"""
    if not recipient_ok(to):
        raise PermissionError('只允许自动发给 Muse Mail（@muse.ai），其他邮件要先经 Shuning 授权')
    m = EmailMessage(); m['From'] = sender; m['To'] = to; m['Subject'] = subject; m.set_content(body)
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ssl.create_default_context(), timeout=30) as s:
        s.login(sender, password); s.send_message(m)


class Waker:
    def __init__(self, db, env, send=smtp_send, log=print):
        self.db, self.log, self.send = db, log, send
        self.to, self.sender = env.get('MUSE_MAIL', ''), env.get('MUSE_SENDER', '')
        self.pw = (env.get('MUSE_SENDER_PASSWORD') or '').replace(' ', '')   # Gmail 显示的应用专用密码带空格
        self.sent = []   # 最近发出的时间（总量保护）

    @property
    def on(self):
        return bool(self.db and recipient_ok(self.to) and self.sender and self.pw)

    def due(self, now):
        """返回 (任务号, 原因)；不用发返回 None。"""
        rows, _ = self.db.q(f"SELECT id, status, created, not_before, claimed, beat, events FROM {M.TABLE} WHERE status IN ('waiting','working') ORDER BY created", [])
        seen = M.last_seen(self.db); seen_at = None if seen is None else now - seen
        for r in rows:
            ev = M._j(r.get('events'), [])
            wakes = [e['t'] for e in ev if e['what'] == 'wake_sent']
            last = max(wakes) if wakes else None
            if r['status'] == 'waiting':
                nb = float(r['not_before']) if r.get('not_before') else None
                if nb and nb > now:
                    continue   # 还在等额度
                back = max([e['t'] for e in ev if e['what'] == 'requeued'], default=0)   # 取走没做、放回来的
                since = max(float(r['created']), nb or 0, back)
                if last is None or last < since:
                    return r['id'], '取走没开始，重新排队' if back and since == back else '额度恢复了' if nb else '新任务'
                if now - since >= M.NO_REPLY_S and (seen_at is None or seen_at < since) and now - last >= RESEND_S:
                    return r['id'], 'Muse 半小时没响应'
            else:
                beat = float(r.get('beat') or r['claimed'])
                if now - beat >= M.NO_REPLY_S and (last is None or now - last >= RESEND_S):
                    return r['id'], 'Muse 取走后半小时没动静'
        return None

    def tick(self, now=None):
        if not self.on:
            return None
        now = now or time.time()
        for rid in M.requeue_stalled(self.db, now):
            self.log('Muse 取走后没动静，重新排队：', rid)
        self.sent = [t for t in self.sent if now - t < 3600]
        if (self.sent and now - self.sent[-1] < GAP_S) or len(self.sent) >= PER_HOUR:
            return None
        d = self.due(now)
        if not d:
            return None
        rid, why = d
        try:
            self.send(self.sender, self.pw, self.to, M.WAKE_SUBJECT, wake_body(rid))
        except Exception as e:
            self.sent.append(now)   # 失败也占一次额度，免得每 15 秒重试
            M.log(self.db, rid, 'wake_failed', at=now, error=f'{type(e).__name__}: {str(e)[:120]}')
            self.log('叫醒邮件没发出：', type(e).__name__)
            return None
        self.sent.append(now)
        M.log(self.db, rid, 'wake_sent', at=now, by='MyStudio 自动', why=why)
        self.log('已自动发叫醒邮件给 Muse：', rid, why)
        return rid

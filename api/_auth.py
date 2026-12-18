"""Vercel 端配置与登录。云端不放 Compass 密钥（公司网关拒绝公网提交），生成由 Mac 从队列取走执行。

登录（Shuning 2026-12-18 定）：用 fuofuo.com 的账号，不再用家庭口令。
fuofuo.com 的登录 cookie 设在 .fuofuo.com 上，浏览器访问 myvideo.fuofuo.com 时会带过来；
这里拿它去问 fuofuo.com 自己的 /api/auth/session（和 FamilyBalance 网关同一做法，不需要 Fuofuo 的密钥）。
只有家人（admin / member）能用；其他角色（如只能用健康 app 的账号）拒绝。
"""
import hashlib, os, time

MAX_JOB_USD = float(os.environ.get('MAX_JOB_USD', '30'))
WORKER_STALE_S = 90   # Mac 心跳超过 90 秒算离线
SESSION_URL = 'https://fuofuo.com/api/auth/session'
LOGIN_URL = 'https://fuofuo.com/login'
COOKIES = ('__Secure-authjs.session-token', 'authjs.session-token')
FULL_ACCESS = ('admin', 'member')
CACHE_S = 60
_cache = {}


def configured():
    return all(os.environ.get(k) for k in ('TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN', 'BLOB_READ_WRITE_TOKEN'))


def session_cookies(header):
    """只挑 fuofuo 的登录 cookie（太长时会分块成 name.0、name.1…），别的 cookie 不转发。"""
    out = []
    for part in (header or '').split(';'):
        k, _, v = part.strip().partition('=')
        if any(k == c or (k.startswith(c + '.') and k[len(c) + 1:].isdigit()) for c in COOKIES):
            out.append(f'{k}={v}')
    return '; '.join(sorted(out))


def _ask(cookie, tries=3):
    """问 fuofuo.com 这个 cookie 是谁。连不上或出错就再试，最多 3 次（每次 4 秒，合计不超过接口的 15 秒上限）；都不行才报错（调用方回 503，不当成没登录）。"""
    import requests
    last = None
    for i in range(tries):
        if i:
            time.sleep(0.6 * i)
        try:
            r = requests.get(SESSION_URL, headers={'Cookie': cookie, 'Accept': 'application/json'}, timeout=4)
            if r.status_code == 200:
                return (r.json() or {}).get('user')
            last = RuntimeError(f'fuofuo.com 返回 {r.status_code}')
        except Exception as e:  # 超时、断网、返回的不是 JSON
            last = e
    raise last


def user_of(header, ask=None):
    """返回 {id, username, name, role} 或 None（没登录）。结果缓存 60 秒，减少往返。"""
    cookie = session_cookies(header)
    if not cookie:
        return None
    key = hashlib.sha256(cookie.encode()).hexdigest()
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    u = (ask or _ask)(cookie)
    u = dict(id=u['id'], username=u.get('username') or '', name=u.get('name') or u.get('username') or '', role=u.get('role') or '') if u and u.get('id') else None
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = (time.time() + CACHE_S, u)
    return u


def has_full_access(role):
    return role in ('', None) or role in FULL_ACCESS   # 早期会话没有 role，那时只有家人有账号


def require(h, send):
    """接口入口：通过返回用户，不通过已经回了错误、返回 None。"""
    if not configured():
        send(h, 403, {'error': '云端还没配置队列'}); return None
    try:
        u = user_of(h.headers.get('Cookie', ''))
    except Exception:
        send(h, 503, {'error': '暂时连不上 fuofuo.com 核对登录，请稍后再试'}); return None
    if not u:
        send(h, 401, {'error': '请先登录 fuofuo.com', 'login': LOGIN_URL}); return None
    if not has_full_access(u['role']):
        send(h, 403, {'error': '这个账号不能使用 AI 视频'}); return None
    return u

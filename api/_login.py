"""MyStudio 自己记住的登录（Shuning 2026-12-19：登录过就别再让我登录）。

fuofuo.com 认出本人后，这里另发一份只给 myvideo.fuofuo.com 用的登录：随机字符串放在 HttpOnly cookie 里，库里只存它的哈希。
之后 fuofuo 的 cookie 丢了、或 fuofuo 暂时连不上，都照样认得人；每次打开续期，400 天不用才过期（浏览器允许的上限）。
以 fuofuo 为准的三种情况：换了别的账号登录 → 跟着换；在 fuofuo 点了「退出」（留下 fuofuo_out 记号）→ 一起退出；账号不再是家人 → 拒绝。
需要重新登录时记一行 MyVideoLoginLog（缺了哪份登录、什么浏览器），下次再有人说「又要登录」就有据可查。
"""
import hashlib, re, secrets, time

COOKIE = '__Host-mystudio-login'     # __Host-：浏览器保证只有本站能写，别的 *.fuofuo.com 网站盖不掉
OUT = 'fuofuo_out'                   # Fuofuo 的「退出」按钮留下的记号（.fuofuo.com 共享），重新登录时清掉
DAYS = 400
CACHE_S = 60
_cache = {}


def cookie_of(header, name):
    for part in (header or '').split(';'):
        k, _, v = part.strip().partition('=')
        if k == name and v:
            return v
    return ''


def signed_out(header):
    return cookie_of(header, OUT) == '1'


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def find(db, header, fresh=False):
    """cookie → {id, username, name, role, seen}；没有、过期或伪造的返回 None。库连不上会抛错（调用方别当成没登录）。"""
    token = cookie_of(header, COOKIE)
    if not re.fullmatch(r'[\w-]{40,60}', token or ''):
        return None
    h = _hash(token); hit = _cache.get(h)
    if hit and not fresh and hit[0] > time.time():
        return hit[1]
    rows, _ = db.q('SELECT owner, username, name, role, seen FROM MyVideoLogin WHERE id=?', [h])
    r = rows[0] if rows else None
    u = dict(id=r['owner'], username=r['username'] or '', name=r['name'] or '', role=r['role'] or '', seen=float(r['seen'])) if r and float(r['seen']) > time.time() - DAYS * 86400 else None
    if len(_cache) > 500:
        _cache.clear()
    _cache[h] = (time.time() + CACHE_S, u)
    return u


def _set(token, age=DAYS * 86400):
    return ('Set-Cookie', f'{COOKIE}={token}; Path=/; Max-Age={age}; HttpOnly; Secure; SameSite=Lax')


def keep(db, header, user, ua=''):
    """fuofuo 刚认出 user：没有自己的登录就发一份，有就续期；换了人就作废旧的。返回要下发的 Set-Cookie。"""
    token = cookie_of(header, COOKIE); old = find(db, header, fresh=True); now = time.time()
    if old and old['id'] == user['id']:
        if now - old['seen'] > 3600 or old['role'] != user['role']:
            db.q('UPDATE MyVideoLogin SET seen=?, username=?, name=?, role=? WHERE id=?', [now, user['username'], user['name'], user['role'], _hash(token)])
            _cache.pop(_hash(token), None)
        return _set(token)
    if old:
        drop(db, header)
    token = secrets.token_urlsafe(32)
    db.q('INSERT INTO MyVideoLogin (id, owner, username, name, role, created, seen, ua) VALUES (?,?,?,?,?,?,?,?)',
         [_hash(token), user['id'], user['username'], user['name'], user['role'], now, now, (ua or '')[:200]])
    return _set(token)


def renew(db, header, own):
    """只靠自己的登录进来的：续期。"""
    token = cookie_of(header, COOKIE)
    if time.time() - own['seen'] > 3600:
        db.q('UPDATE MyVideoLogin SET seen=? WHERE id=?', [time.time(), _hash(token)]); _cache.pop(_hash(token), None)
    return _set(token)


def drop(db, header):
    """作废自己的登录，返回清 cookie 的头。"""
    token = cookie_of(header, COOKIE)
    if token:
        db.q('DELETE FROM MyVideoLogin WHERE id=?', [_hash(token)]); _cache.pop(_hash(token), None)
    return _set('', 0)


def note(db, header, what, ua=''):
    """记下登录状态的异常，只留 60 天。只记浏览器，不记爬虫和脚本；记不成不影响使用。"""
    if 'Mozilla' not in (ua or ''):
        return
    try:
        from _auth import session_cookies
        info = f'{what}；fuofuo cookie {"有" if session_cookies(header) else "没有"}，自己的 cookie {"有" if cookie_of(header, COOKIE) else "没有"}，点过退出 {"是" if signed_out(header) else "否"}'
        db.q('INSERT INTO MyVideoLoginLog (at, info, ua) VALUES (?,?,?)', [time.time(), info, ua[:200]])
        db.q('DELETE FROM MyVideoLoginLog WHERE at < ?', [time.time() - 60 * 86400])
    except Exception:
        pass

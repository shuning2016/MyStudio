"""每个人只看得到、只改得了自己的任务和素材库。

Owned(db, owner) 和 db 的用法完全一样（q(sql, args)），只是对 MyVideoJob / MyVideoFolder / MyVideoAsset 自动加上 owner 条件：
- INSERT 自动写 owner；SELECT / UPDATE / DELETE 自动加 “owner=? AND (原条件)”。
其他表（MyVideoWorker）原样通过。Mac 的取件员、素材库处理程序用原始 db，处理所有人的任务。
"""
import re

SCOPED = ('MyVideoJob', 'MyVideoFolder', 'MyVideoAsset')
MIGRATE = [f'ALTER TABLE {t} ADD COLUMN owner TEXT' for t in SCOPED]   # 表都很小，不另建索引


def migrate(db, default_owner=None):
    """给三张表加 owner 列（已有就跳过）；之前的数据归 default_owner。"""
    for s in MIGRATE:
        try:
            db.q(s, [])
        except Exception as e:
            if 'duplicate column' not in str(e).lower():
                raise
    from _stop import ensure
    ensure(db)
    if default_owner:
        for t in SCOPED:
            db.q(f'UPDATE {t} SET owner=? WHERE owner IS NULL', [default_owner])


class Owned:
    def __init__(self, db, owner):
        if not owner:
            raise ValueError('没有用户')
        self.db, self.owner = db, owner

    def q(self, sql, args=()):
        args = list(args)
        m = re.match(r'\s*(SELECT|UPDATE|DELETE|INSERT)\b', sql, re.I)
        tables = re.findall(r'\b(?:FROM|INTO|UPDATE)\s+"?(\w+)', sql, re.I)
        if not m or not any(t in SCOPED for t in tables):
            return self.db.q(sql, args)
        if re.search(r'\bJOIN\b|\(\s*SELECT\b', sql, re.I):
            raise PermissionError('按用户隔离的表不支持联表或子查询')
        if m.group(1).upper() == 'INSERT':
            mm = re.match(r'(\s*INSERT\s+INTO\s+"?\w+"?\s*\()(.*?)(\)\s*VALUES\s*\()(.*)$', sql, re.I | re.S)
            if not mm or 'owner' in mm.group(2).lower():
                raise PermissionError('INSERT 格式不支持')
            return self.db.q(f'{mm.group(1)}owner, {mm.group(2)}{mm.group(3)}?, {mm.group(4)}', [self.owner] + args)
        tail = re.search(r'\s(ORDER\s+BY|GROUP\s+BY|LIMIT)\b', sql, re.I)
        end = tail.start() if tail else len(sql)
        w = re.search(r'\sWHERE\s', sql[:end], re.I)
        if w:
            sql2 = sql[:w.end()] + 'owner=? AND (' + sql[w.end():end] + ')' + sql[end:]
            pos = w.end()
        else:
            sql2 = sql[:end] + ' WHERE owner=?' + sql[end:]
            pos = end
        k = sql[:pos].count('?')
        return self.db.q(sql2, args[:k] + [self.owner] + args[k:])

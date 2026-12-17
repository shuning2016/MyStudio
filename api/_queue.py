"""任务队列（方案 B2）：手机提交 → Vercel 写队列 → Mac 取任务交给 Compass → 结果写回。
- 队列与状态：Turso 表 MyVideoJob / MyVideoWorker（只碰这两张表，全部参数化）。
- 照片：Vercel Blob（随机文件名，Mac 取走后立即删除，1 天自动过期兜底）。
- Veo 等只能内网打开的视频：Mac 转存到 Blob（随机文件名，7 天自动过期）。
"""
import json, os, re, time
import requests

TABLES = ('MyVideoJob', 'MyVideoWorker')
BLOB_API = 'https://vercel.com/api/blob'


# ---------------- Turso（HTTP pipeline） ----------------
def check_tables(sql):
    """只允许访问 MyVideo 两张表（这个库同时是 Fuofuo 家庭网站的正式库）。"""
    names = [n for n in re.findall(r'\b(?:FROM|INTO|UPDATE|JOIN|TABLE)\s+(?:IF\s+NOT\s+EXISTS\s+)?"?(\w+)', sql, re.I)
             if n.upper() not in ('SET', 'SELECT')]
    if not names or any(n not in TABLES for n in names):
        raise PermissionError('只允许访问 MyVideo 表：' + ','.join(names))


class Turso:
    def __init__(self, url, token):
        self.url = url.replace('libsql://', 'https://').rstrip('/') + '/v2/pipeline'
        self.h = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}

    def q(self, sql, args=()):
        check_tables(sql)
        conv = []
        for a in args:
            if a is None:
                conv.append({'type': 'null'})
            elif isinstance(a, bool) or isinstance(a, int):
                conv.append({'type': 'integer', 'value': str(int(a))})
            elif isinstance(a, float):
                conv.append({'type': 'float', 'value': a})
            else:
                conv.append({'type': 'text', 'value': str(a)})
        body = {'requests': [{'type': 'execute', 'stmt': {'sql': sql, 'args': conv}}, {'type': 'close'}]}
        r = requests.post(self.url, headers=self.h, json=body, timeout=20)
        r.raise_for_status()
        res = r.json()['results'][0]
        if res['type'] != 'ok':
            raise RuntimeError(str(res)[:300])
        rs = res['response']['result']
        cols = [c['name'] for c in rs['cols']]
        rows = [dict(zip(cols, [c.get('value') for c in row])) for row in rs['rows']]
        return rows, rs.get('affected_row_count', 0)


def turso_from_env(env=os.environ):
    url, tok = env.get('TURSO_DATABASE_URL', ''), env.get('TURSO_AUTH_TOKEN', '')
    return Turso(url, tok) if url and tok else None


# ---------------- 任务行 ----------------
def job_row_to_dict(r):
    return {'id': r['id'], 'created': float(r['created']), 'updated': float(r['updated']), 'status': r['status'],
            'prompt': r['prompt'], 'params': json.loads(r['params']), 'tasks': json.loads(r['tasks']), 'error': r.get('error')}


def worker_age(db):
    rows, _ = db.q("SELECT heartbeat FROM MyVideoWorker WHERE id='mac'")
    return (time.time() - float(rows[0]['heartbeat'])) if rows else None


# ---------------- Vercel Blob（HTTP） ----------------
class Blob:
    def __init__(self, token):
        self.token = token
        self.h = {'authorization': 'Bearer ' + token, 'x-api-version': '13', 'x-vercel-blob-store-id': token.split('_')[3]}

    def put(self, pathname, data, content_type, ttl_days=None):
        h = dict(self.h, **{'x-vercel-blob-access': 'public', 'x-content-type': content_type, 'x-add-random-suffix': '1'})
        if ttl_days:
            h['x-ttl-days'] = str(ttl_days)
        if len(data) <= 50 * 1024 * 1024:
            r = requests.put(f'{BLOB_API}/', params={'pathname': pathname}, headers=h, data=data, timeout=600)
            r.raise_for_status()
            return r.json()['url']
        return self._multipart(pathname, data, h)

    def _multipart(self, pathname, data, h, part=8 * 1024 * 1024):
        from urllib.parse import quote
        r = requests.post(f'{BLOB_API}/mpu', params={'pathname': pathname}, headers=dict(h, **{'x-mpu-action': 'create'}), timeout=60)
        r.raise_for_status()
        up = r.json(); key = quote(up['key'], safe=''); parts = []
        for i in range(0, len(data), part):
            n = i // part + 1
            r = requests.post(f'{BLOB_API}/mpu', params={'pathname': pathname}, data=data[i:i + part], timeout=600,
                              headers=dict(self.h, **{'x-mpu-action': 'upload', 'x-mpu-key': key,
                                                      'x-mpu-upload-id': up['uploadId'], 'x-mpu-part-number': str(n)}))
            r.raise_for_status()
            parts.append({'partNumber': n, 'etag': r.json()['etag']})
        r = requests.post(f'{BLOB_API}/mpu', params={'pathname': pathname}, json=parts, timeout=120,
                          headers=dict(h, **{'x-mpu-action': 'complete', 'x-mpu-key': key, 'x-mpu-upload-id': up['uploadId'],
                                             'content-type': 'application/json'}))
        r.raise_for_status()
        return r.json()['url']

    def delete(self, urls):
        if urls:
            requests.post(f'{BLOB_API}/delete', headers=dict(self.h, **{'content-type': 'application/json'}),
                          json={'urls': list(urls)}, timeout=30)

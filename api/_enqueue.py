"""旧的一步下单入队逻辑（原 api/generate.py）。线上页面早已改走 plan + confirm；2026-12-22 删掉网页入口省一个 Vercel 函数，
只留给 Mac 本机服务的 /api/generate 路由和 relay_test 用。"""
import base64, json, os, sys, time, uuid
sys.path.insert(0, os.path.dirname(__file__))
from _core import plan, make_tasks, job_total  # noqa: E402
from _auth import MAX_JOB_USD  # noqa: E402


def enqueue(req, db, blob):
    """校验并入队，返回任务字典。本机测试直接调用这个函数。"""
    prompt = (req.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('请先写提示词')
    if not req.get('tools'):
        raise ValueError('至少选择 1 个 AI 工具')
    images = req.get('images') or []
    for u in images:
        if not (isinstance(u, str) and u.startswith('data:image/') and ',' in u):
            raise ValueError('照片格式不对')
        base64.b64decode(u.split(',', 1)[1], validate=True)
    req['count'] = max(1, min(4, int(req.get('count', 1))))
    p = plan(req)
    total, _ = job_total(p)
    if total > MAX_JOB_USD:
        raise ValueError(f'预估 ${total} 超过单次上限 ${MAX_JOB_USD}，请降低清晰度、时长或数量')
    if 'kling' in req['tools'] and not images:
        raise ValueError('可灵需要至少 1 张照片')
    jid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]
    params = {k: req[k] for k in ('resolution', 'duration', 'ratio', 'count', 'tools')} | {
        'est_usd': total, 'n_images': len(images), 'audio': p[0]['audio'] if p else True,
        'sound': p[0]['sound'] if p else 'music'}
    tasks = make_tasks(p)
    # 照片只给 Mac 用：随机文件名、1 天自动过期，Mac 取走后立即删除
    url = blob.put(f'myvideo/req/{jid}.json', json.dumps({'images': images}).encode(), 'application/json', ttl_days=1)
    now = time.time()
    db.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks, request_url) VALUES (?,?,?,?,?,?,?,?)',
         [jid, now, now, 'queued', prompt, json.dumps(params, ensure_ascii=False), json.dumps(tasks, ensure_ascii=False), url])
    return {'id': jid, 'created': now, 'status': 'queued', 'prompt': prompt, 'params': params, 'tasks': tasks}


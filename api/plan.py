"""POST /api/plan — 第一步（约 $0.05）：照片存 Blob → 排队等 Mac 看图、选工具、写分镜（status=plan_queued）。
auto=true 时 Mac 写完分镜直接开始生成（“跳过分镜”），所以这里先按推荐范围的最高价做预算检查。"""
import base64, json, os, sys, time, uuid
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import plan_estimate, sound_of, MAX_TOTAL_S, TOOLS  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import allowed, configured, MAX_JOB_USD  # noqa: E402

LIMIT = int(4.4 * 1024 * 1024)
MAX_PHOTOS = 9


def new_plan_job(req, db, blob, max_usd=MAX_JOB_USD, lib_db=None):
    """images 里可以混放现传的照片（data: 链接）和素材库引用（{asset, frame}）；lib_db 是素材库所在的库，默认同 db。"""
    prompt = (req.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('请先写想法')
    images = req.get('images') or []
    if len(images) > MAX_PHOTOS:
        raise ValueError(f'最多 {MAX_PHOTOS} 张照片')
    for u in images:
        if isinstance(u, dict):
            continue   # 素材库引用，下面统一检查
        if not (isinstance(u, str) and u.startswith('data:image/') and ',' in u):
            raise ValueError('照片格式不对')
        base64.b64decode(u.split(',', 1)[1], validate=True)
    from _library import check_refs
    music, skills = None, []
    if any(isinstance(u, dict) for u in images) or req.get('music_asset') or req.get('skill_assets'):
        music, skills = check_refs(lib_db or db, images, req.get('music_asset'), req.get('skill_assets'))
    images = [{'asset': u['asset'], 'frame': u.get('frame', 'first')} if isinstance(u, dict) else u for u in images]
    tools = [t for t in (req.get('tools') or []) if t in TOOLS]
    if tools == ['kling'] and not images:
        raise ValueError('可灵需要至少 1 张照片')
    dur = max(3, min(MAX_TOTAL_S, int(req.get('duration') or 10)))
    params = dict(mode='storyboard', duration=dur, sound=sound_of(req), tools=tools,
                  resolution=req.get('resolution') or '1080p', ratio=req.get('ratio') or 'adaptive',
                  count=max(1, min(4, int(req.get('count') or 1))), n_images=len(images), auto=bool(req.get('auto')))
    if music:
        params.update(music_asset=music, sound='music')
    if skills:
        params['skill_assets'] = skills
    lo, hi = plan_estimate(dict(params, image_count=len(images)))
    if params['auto'] and hi > max_usd:
        raise ValueError(f'预估最高 ${hi} 超过单次上限 ${max_usd}，请降低清晰度、时长或数量')
    params['est_range'] = [lo, hi]
    jid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]
    url = blob.put(f'myvideo/req/{jid}.json', json.dumps({'images': images}).encode(), 'application/json', ttl_days=1) if images else None
    now = time.time()
    db.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks, request_url) VALUES (?,?,?,?,?,?,?,?)',
         [jid, now, now, 'plan_queued', prompt, json.dumps(params, ensure_ascii=False), '[]', url])
    return {'id': jid, 'created': now, 'status': 'plan_queued', 'prompt': prompt, 'params': params, 'tasks': []}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not configured():
            return send(self, 403, {'error': '云端还没配置队列，暂时不能生成'})
        if not allowed(self):
            return send(self, 401, {'error': '家庭口令不对'})
        try:
            req = body(self, LIMIT)
        except ValueError:
            return send(self, 413, {'error': '照片总大小超过 4MB，请减少张数'})
        from _mvqueue import turso_from_env, Blob
        try:
            job = new_plan_job(req, turso_from_env(), Blob(os.environ['BLOB_READ_WRITE_TOKEN']))
        except (ValueError, KeyError, TypeError, LookupError) as e:
            return send(self, 400, {'error': str(e)})
        send(self, 200, job)

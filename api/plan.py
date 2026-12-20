"""POST /api/plan — 第一步（约 $0.05）：照片存 R2 → 排队等 Mac 看图、选工具、写分镜（status=plan_queued）。
auto=true 时 Mac 写完分镜直接开始生成（“跳过分镜”），所以这里先按推荐范围的最高价做预算检查。"""
import base64, json, os, re, sys, time, uuid
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import DEFAULT_RES, plan_estimate, sound_of, MAX_TOTAL_S, TOOLS  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import require, MAX_JOB_USD  # noqa: E402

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
    # 续做时手机只有缩略图。只允许引用同一队列、仍在等待确认的分镜原图。
    sources = {}
    normalized = []
    sent = req.get('dates') if isinstance(req.get('dates'), list) else []
    dates = []   # 每张照片的拍摄日期（手机读 EXIF 得到；位置等隐私信息早已去掉），片尾字卡用
    for i, u in enumerate(images):
        d = sent[i] if i < len(sent) else ''
        dates.append(d if isinstance(d, str) and re.fullmatch(r'(19[9]\d|20\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])', d) and isinstance(u, str) else '')
        if isinstance(u, dict) and 'draft' in u:
            jid, index = u.get('draft'), u.get('index')
            if not isinstance(jid, str) or not re.fullmatch(r'[0-9]{8}-[0-9]{6}-[a-f0-9]{6}', jid):
                raise ValueError('分镜编号不正确')
            if jid not in sources:
                rows, _ = db.q("SELECT params FROM MyVideoJob WHERE id=? AND status IN ('planned','plan_failed')", [jid])
                sources[jid] = json.loads(rows[0]['params']) if rows else {}
            src = sources[jid]
            if type(index) is not int or not 0 <= index < len(src.get('photo_previews', [])):
                raise ValueError('原分镜照片已不可用，请重新添加照片')
            normalized.append({'draft': jid, 'index': index})
            dates[len(normalized) - 1] = (src.get('photo_dates') or [''] * (index + 1))[index] if index < len(src.get('photo_dates') or []) else ''
        elif isinstance(u, dict):
            normalized.append({'asset': u.get('asset'), 'frame': u.get('frame', 'first')})
        else:
            if not (isinstance(u, str) and u.startswith('data:image/') and ',' in u):
                raise ValueError('照片格式不对')
            base64.b64decode(u.split(',', 1)[1], validate=True)
            normalized.append(u)
    images = normalized
    from _library import check_refs
    music, skills = None, []
    assets = [u for u in images if isinstance(u, dict) and 'asset' in u]
    if assets or req.get('music_asset') or req.get('skill_assets'):
        music, skills = check_refs(lib_db or db, assets, req.get('music_asset'), req.get('skill_assets'))
    tools = [t for t in (req.get('tools') or []) if t in TOOLS]
    if tools == ['kling'] and not images:
        raise ValueError('可灵需要至少 1 张照片')
    dur = max(3, min(MAX_TOTAL_S, int(req.get('duration') or 10)))
    params = dict(mode='storyboard', duration=dur, sound=sound_of(req), tools=tools,
                  resolution=req.get('resolution') or DEFAULT_RES, ratio=req.get('ratio') or 'adaptive',
                  count=max(1, min(4, int(req.get('count') or 1))), n_images=len(images), auto=bool(req.get('auto')))
    if any(dates):
        params['photo_dates'] = dates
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
        u = require(self, send)
        if not u:
            return
        try:
            req = body(self, LIMIT)
        except ValueError:
            return send(self, 413, {'error': '照片总大小超过 4MB，请减少张数'})
        from _mvqueue import turso_from_env, store_from_env
        try:
            from _owner import Owned
            db = Owned(turso_from_env(), u['id'])
            job = new_plan_job(req, db, store_from_env(), lib_db=db)
        except (ValueError, KeyError, TypeError, LookupError) as e:
            return send(self, 400, {'error': str(e)})
        send(self, 200, job)

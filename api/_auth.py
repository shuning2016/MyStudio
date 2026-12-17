"""Vercel 端配置与家庭口令。云端不放 Compass 密钥（公司网关拒绝公网提交），生成由 Mac 从队列取走执行。"""
import hmac, os

CODE = os.environ.get('VIDEO_ACCESS_CODE', '')
MAX_JOB_USD = float(os.environ.get('MAX_JOB_USD', '30'))
WORKER_STALE_S = 90   # Mac 心跳超过 90 秒算离线


def configured():
    return all(os.environ.get(k) for k in ('TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN', 'BLOB_READ_WRITE_TOKEN', 'VIDEO_ACCESS_CODE'))


def allowed(h):
    got = h.headers.get('X-Access-Code', '')
    return configured() and bool(got) and hmac.compare_digest(got.strip(), CODE)

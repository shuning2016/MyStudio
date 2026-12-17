"""Vercel 端配置与访问口令。密钥只在 Vercel 环境变量里。"""
import hmac, os

BASE = os.environ.get('COMPASS_BASE_URL', '').rstrip('/')
TOKEN = os.environ.get('COMPASS_AUTH_TOKEN', '')
CODE = os.environ.get('VIDEO_ACCESS_CODE', '')
MAX_JOB_USD = float(os.environ.get('MAX_JOB_USD', '30'))


def configured():
    return bool(BASE and TOKEN and CODE)


def allowed(h):
    got = h.headers.get('X-Access-Code', '')
    return configured() and bool(got) and hmac.compare_digest(got.strip(), CODE)

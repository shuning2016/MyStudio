"""合并的 Vercel 函数：页面信息（/api/tools、/api/estimate）。网址不变，vercel.json 转发过来（见 _route.py）。"""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
import _tools  # noqa: E402
import _estimate  # noqa: E402
from _route import dispatcher  # noqa: E402

class handler(dispatcher({'tools': _tools.handler, 'estimate': _estimate.handler})):   # 写成 class 语句：Vercel 按「handler 类」识别入口
    pass

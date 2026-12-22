"""合并的 Vercel 函数：任务查询（/api/job、/api/jobs）。网址不变，vercel.json 转发过来（见 _route.py）。"""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
import _job  # noqa: E402
import _jobs  # noqa: E402
from _route import dispatcher  # noqa: E402

class handler(dispatcher({'job': _job.handler, 'jobs': _jobs.handler})):   # 写成 class 语句：Vercel 按「handler 类」识别入口
    pass

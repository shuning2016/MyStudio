"""写动作提示词、成片复核先用个人 Codex（PX，GPT-6.3 Astra），出错换 Claude。假的 codex / claude 程序，不联网。
运行：python3 tests/codex_px_test.py"""
import json, os, subprocess, sys
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api')]
from planner import Planner, PlanError, CODEX_BIN, CLAUDE_BIN   # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


class Run:
    def __init__(self, px='ok'): self.px = px; self.calls = []
    def __call__(self, cmd, input=None, env=None, cwd=None, **k):
        imgs = [cmd[i + 1] for i, x in enumerate(cmd) if x == '-i']
        self.calls.append(dict(cmd=cmd, input=input, env=env, cwd=cwd, imgs=[Path(f).read_bytes() for f in imgs], tool='codex' if cmd[0] == CODEX_BIN else 'claude'))
        if cmd[0] == CODEX_BIN:
            if self.px == 'hang':
                raise subprocess.TimeoutExpired(cmd, 900)
            if self.px == 'limit':
                return subprocess.CompletedProcess(cmd, 1, json.dumps({'type': 'turn.failed', 'error': {'message': "You've hit your usage limit"}}) + '\n', '')
            Path(cmd[cmd.index('-o') + 1]).write_text('说明文字' if self.px == 'text' else '{"prompts": {"0": "ok"}}\n\n{"extra": 1}' if self.px == 'two' else '{"prompts": {"0": "ok"}}')
            return subprocess.CompletedProcess(cmd, 0, json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 900, 'output_tokens': 50}}) + '\n', '')
        res = dict(type='result', is_error=False, result='{"from": "claude"}', usage=dict(input_tokens=1, output_tokens=1))
        return subprocess.CompletedProcess(cmd, 0, json.dumps(res) + '\n', '')


os.environ['OPENAI_API_KEY'] = 'should-not-leak'
content = [{'type': 'text', 'text': '第一镜'}, {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,QUJD'}}, {'type': 'text', 'text': '第二镜'}, {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,REVG'}}]
r = Run(); p = Planner('b', 't', accounts=('pro',), codex='/x/.codex-personal', run=r, log=lambda *a: None)
out = p.chat(content, step='导演提示词·动画'); c = r.calls[0]
check('写动作提示词先走 PX 的 GPT-6.3 Astra', c['tool'] == 'codex' and c['cmd'][c['cmd'].index('-m') + 1] == 'gpt-6.3-astra' and out == '{"prompts": {"0": "ok"}}')
check('图片按顺序传、文字里标出位置', c['imgs'] == [b'ABC', b'DEF'] and '第一镜\n[图片 1]\n第二镜\n[图片 2]' in c['input'])
check('提示词从标准输入传，不会一直等输入', c['cmd'][-1] == '-' and c['input'])
check('只读、不请求批准、不存会话、空目录', all(x in c['cmd'] for x in ('read-only', 'approval_policy="never"', '--ephemeral')) and not os.path.exists(c['cwd']))
check('用个人 Codex 登录，不带 OpenAI 密钥', c['env']['CODEX_HOME'] == '/x/.codex-personal' and 'OPENAI_API_KEY' not in c['env'])
u = p.take_usage()[0]; check('记账：PX、不花钱', u['account'] == 'PX' and u['usd'] == 0 and u['tokens_in'] == 900)
p.chat(content, step='成片复核'); check('成片复核先走 Claude Opus（2026-12-22：不和写提示词同一个首选）', r.calls[-1]['tool'] == 'claude' and 'claude-opus-5-5' in r.calls[-1]['cmd'] and p.last_model == 'claude-opus-5-5')
p.chat(content, step='写分镜'); check('写分镜不走 PX，用 Claude Opus', r.calls[-1]['tool'] == 'claude' and 'claude-opus-5-5' in r.calls[-1]['cmd'])
p.chat(content, step='看图'); check('看图仍是 Claude', r.calls[-1]['tool'] == 'claude')

for st, name in (('limit', 'PX 用满'), ('hang', 'PX 15 分钟没回答'), ('text', 'PX 回的不是 JSON')):
    r = Run(px=st); p = Planner('b', 't', accounts=('pro',), codex='/x', run=r, log=lambda *a: None)
    out = p.chat(content, step='导演提示词·kling')
    check(f'{name}：自动换 Claude Opus', [x['tool'] for x in r.calls] == ['codex', 'claude'] and out == '{"from": "claude"}')

r = Run(); p = Planner('b', 't', accounts=('pro',), run=r, log=lambda *a: None)
p.chat(content, step='导演提示词·kling'); check('没配 PX（MYSTUDIO_CODEX=off）：直接用 Claude', [x['tool'] for x in r.calls] == ['claude'])
from planner import parse_json
check('JSON 后面又跟一段：取第一个', parse_json('好的\n{"prompts": {"0": "a"}}\n\n{"x": 1}') == {'prompts': {'0': 'a'}})
check('JSON 前面有说明文字', parse_json('说明 {不是json} 再来 {"a": {"b": 1}} 结束') == {'a': {'b': 1}})
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

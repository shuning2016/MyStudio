"""Claude 走 Shuning 自己的订阅（claude -p）：传图、换账号、都满了报清楚、没登录、出错换模型。假的 claude 程序，不联网。
运行：python3 tests/claude_cli_test.py"""
import json, os, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api')]
from planner import Planner, PlanError, ACCOUNT_BAD   # noqa: E402
from _mvqueue import LocalDB, worker_note             # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


class Run:
    """state：每个账号的表现 ok / limit / login / badmodel。"""
    def __init__(self, **state): self.state = state; self.calls = []
    def __call__(self, cmd, input=None, env=None, cwd=None, **k):
        acct = env['CLAUDE_CONFIG_DIR'].rsplit('-', 1)[1]; model = cmd[cmd.index('--model') + 1]
        self.calls.append(dict(cmd=cmd, input=json.loads(input), env=env, cwd=cwd, acct=acct, model=model))
        st = self.state.get(acct, 'ok')
        if st == 'badmodel' and 'fable' in model:
            res = dict(type='result', is_error=True, result='API Error: 400 Claude Code does not support this model')
        elif st == 'flag' and not any(c['acct'] == acct for c in self.calls[:-1]):
            res = dict(type='result', is_error=True, result="API Error: Opus 5.5's safeguards flagged this message")
        elif st == 'limit':
            res = dict(type='result', is_error=True, result="You've hit your session limit · resets 12:50am (Asia/Singapore)")
        elif st == 'login':
            res = dict(type='result', is_error=True, result='Invalid API key · Please run /login')
        else:
            res = dict(type='result', is_error=False, result='{"ok": 1}', usage=dict(input_tokens=3, cache_read_input_tokens=700, output_tokens=20))
        return subprocess.CompletedProcess(cmd, 0 if not res['is_error'] else 1, json.dumps(dict(type='system', subtype='init')) + '\n' + json.dumps(res) + '\n', '')


os.environ['ANTHROPIC_API_KEY'] = 'should-not-leak'
r = Run(); p = Planner('b', 't', accounts=('pro', 'pro2'), run=r, log=lambda *a: None)
img = 'data:image/jpeg;base64,QUJD'
out = p.chat([{'type': 'text', 'text': '看图'}, {'type': 'image_url', 'image_url': {'url': img}}], step='看图')
c = r.calls[0]; blocks = c['input']['message']['content']
check('回答取回来', out == '{"ok": 1}')
check('图片按 Messages 格式传进去', blocks[1] == {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': 'QUJD'}})
check('先用 PC_16，用的是 STEP_MODELS 的模型', c['acct'] == 'pro' and c['model'] == 'claude-sonnet-5-5')
check('不带工具、不读设置和 MCP、不存会话、换了系统提示', all(x in c['cmd'] for x in ('--strict-mcp-config', '--no-session-persistence', '--system-prompt')) and c['cmd'][c['cmd'].index('--tools') + 1] == '')
check('不继承本机的 API 密钥和网关', not any(k.startswith('ANTHROPIC_') for k in c['env']) and c['env']['CLAUDE_CONFIG_DIR'].endswith('.claude-pro'))
check('在空目录里跑，读不到项目的 CLAUDE.md', c['cwd'] and not os.path.exists(c['cwd']))
u = p.take_usage()[0]
check('用量记成订阅、不花钱', u['usd'] == 0 and u['account'] == 'PC_16' and u['tokens_in'] == 703)

r = Run(pro='limit'); p = Planner('b', 't', accounts=('pro', 'pro2'), run=r, log=lambda *a: None)
p.chat([{'type': 'text', 'text': 'x'}], step='看图')
check('PC_16 满了自动换 PC_26', [x['acct'] for x in r.calls] == ['pro', 'pro2'] and p.take_usage()[0]['account'] == 'PC_26')

r = Run(pro='limit', pro2='limit'); p = Planner('b', 't', accounts=('pro', 'pro2', 'work'), run=r, log=lambda *a: None)
p.chat([{'type': 'text', 'text': 'x'}], step='看图')
check('两个个人账号都满了才用 CC', [x['acct'] for x in r.calls] == ['pro', 'pro2', 'work'] and p.take_usage()[0]['account'] == 'CC' and r.calls[-1]['env']['CLAUDE_CONFIG_DIR'].endswith('.claude-work'))

r = Run(pro='limit', pro2='limit'); p = Planner('b', 't', accounts=('pro', 'pro2'), run=r, log=lambda *a: None)
try:
    p.chat([{'type': 'text', 'text': 'x'}], step='写分镜'); e = ''
except PlanError as x:
    e = str(x)
check('都满了：说清楚哪天重置，不再换模型白试', '用量上限' in e and '12:50am' in e and len(r.calls) == 2, e)
check('手机顶部会显示这个原因', ACCOUNT_BAD.search(p.blocked))
d = LocalDB(':memory:'); import time
d.q("INSERT INTO MyVideoWorker (id, heartbeat, info) VALUES ('mac', ?, ?)", [time.time(), json.dumps({'net': True, 'ai': p.blocked})])
check('提示里说是订阅满了，不是网络', '订阅' in worker_note(d) and '网络' not in worker_note(d))

r = Run(pro='login', pro2='login'); p = Planner('b', 't', accounts=('pro', 'pro2'), run=r, log=lambda *a: None)
try:
    p.chat([{'type': 'text', 'text': 'x'}], step='看图'); e = ''
except PlanError as x:
    e = str(x)
check('没登录：告诉怎么登录', '没登录' in e and 'CLAUDE_CONFIG_DIR' in e, e)

r = Run(pro='badmodel'); p = Planner('b', 't', accounts=('pro', 'pro2'), run=r, log=lambda *a: None)
p.chat([{'type': 'text', 'text': 'x'}], step='写分镜')
check('Fable 用不了：改用 Opus，不降到 Sonnet', [x['model'] for x in r.calls] == ['claude-fable-5-2', 'claude-opus-5-5'])

r = Run(pro='flag'); p = Planner('b', 't', accounts=('pro', 'pro2'), run=r, log=lambda *a: None)
p.chat([{'type': 'text', 'text': 'x'}], step='导演提示词')
check('安全检查误拦：同一账号再试一次就过', [x['acct'] for x in r.calls] == ['pro', 'pro'])

r = Run(); p = Planner('b', 't', accounts=('pro',), run=r, log=lambda *a: None)
check('检查账号不记账', p.ping() == '' and not p.take_usage() and r.calls[0]['model'] == 'claude-haiku-5-5')
r = Run(pro='limit'); p = Planner('b', 't', accounts=('pro',), run=r, log=lambda *a: None)
check('检查账号发现满了', '用量上限' in p.ping())
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)

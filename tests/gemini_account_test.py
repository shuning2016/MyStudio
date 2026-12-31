"""用自己的 Gemini 账号画图：额度、转 Compass、核对提示词、只给主人用、不留下家里的图。不联网。"""
import base64, json, os, subprocess, sys, tempfile
from pathlib import Path
from types import SimpleNamespace as NS
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'api')]
import animator, worker
from gemini_account import AccountOut, GeminiAccount, flatten
from planner import Planner, PlanError

bad = 0
def check(n, ok, why=''):
    global bad; bad += not ok; print('✅' if ok else '❌', n, '' if ok else why)
def out(f):
    try: f(); return ''
    except AccountOut as e: return str(e)

CID = '11111111-2222-3333-4444-555555555555'
img = lambda b: {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(b).decode()}}
PARTS = [{'text': 'Draw a dog.\nSET: beach'}, {'text': 'SET (empty plate):'}, img(b'AAA'), {'text': 'CHARACTER 西花:'}, img(b'BBB')]

class Agy:
    """假的 agy。left：剩余额度；mode：ok / rewrite / drop / quota / safety / hang。"""
    def __init__(self, left=50, mode='ok'):
        self.left, self.mode, self.brain, self.draws, self.asks, self.env, self.usage = left, mode, Path(tempfile.mkdtemp()), 0, [], None, 0
    def __call__(self, cmd, **k):
        self.env = k['env']
        if cmd[1] == 'usage':
            self.usage += 1
            return NS(stdout='Error: Please sign in to view account usage.' if self.left is None else f'Gemini Models\tWeekly Limit Remaining\t{self.left}%\t2099-01-01T00:00:00Z\n', stderr='')
        self.draws += 1; ask = json.loads(cmd[cmd.index('-p') + 1]); self.asks.append(ask); self.seen = [Path(p).read_bytes() for p in ask['image_paths']]
        assert (Path(k['cwd']) / '.agents/agents/draw.md').exists()
        if self.mode == 'hang': raise subprocess.TimeoutExpired('agy', 1)
        ev = [dict(event='init', conversation_id=CID)]; d = self.brain / CID; (d / '.system_generated/logs').mkdir(parents=True, exist_ok=True)
        if self.mode in ('quota', 'safety'):
            ev.append(dict(event='step_update', step_update=dict(conversation_id=CID, tool_info=dict(error=dict(message='Quota exhausted (429)' if self.mode == 'quota' else 'blocked by safety policy')))))
        else:
            a = dict(Prompt='A nice dog on a sunny beach' if self.mode == 'rewrite' else ask['prompt'], ImagePaths=ask['image_paths'][:1] if self.mode == 'drop' else ask['image_paths'])
            (d / '.system_generated/logs/transcript_full.jsonl').write_text(json.dumps(dict(tool_calls=[dict(name='generate_image', args=a)])) + '\n'); (d / 'frame_1.jpg').write_bytes(b'PIC')
        return NS(stdout='\n'.join(map(json.dumps, ev)), stderr='')

now = [1000.0]
acc = lambda a: GeminiAccount(bin='agy', brain=a.brain, run=a, log=lambda *x: None, clock=lambda: now[0])

t, fs = flatten(PARTS)
check('提示词和参考图对得上号', t.startswith('Draw a dog.') and 'Reference image 1: SET (empty plate):' in t and 'Reference image 2: CHARACTER 西花:' in t and fs == [b'AAA', b'BBB'], t)
os.environ['GEMINI_API_KEY'] = 'x'; a = Agy(); g = acc(a)
check('画成了，参考图按顺序带上', g.draw(PARTS, '16:9') == b'PIC' and a.seen == [b'AAA', b'BBB'] and a.asks[0]['aspect_ratio'] == '16:9')
check('不把按量付费的密钥带进去', 'GEMINI_API_KEY' not in a.env)
check('家里的图不留在会话目录', not (a.brain / CID).exists())
g.draw(PARTS, '16:9'); check('额度一分钟内不重复查', a.usage == 1, a.usage)
check('不支持的画幅转走，不停用账号', '画幅' in out(lambda: g.draw(PARTS, '21:9')) and g.out() == '')
a = Agy(left=1); g = acc(a); check('额度不够就不画，写明恢复时间', '额度用完' in out(lambda: g.draw(PARTS, '16:9')) and '01-01' in g.out() and a.draws == 0, g.out())
a = Agy(left=None); check('没登录说清楚', '没登录' in acc(a).out())
for m, w in (('rewrite', '改写了提示词'), ('drop', '参考图')):
    a = Agy(mode=m); g = acc(a); check(f'{w}的图不用', w in out(lambda: g.draw(PARTS, '16:9')) and not (a.brain / CID).exists())
a = Agy(mode='safety'); g = acc(a); check('拒画只影响这一张', '拒绝' in out(lambda: g.draw(PARTS, '16:9')) and g.out() == '')
for m in ('quota', 'hang'):
    a = Agy(mode=m); g = acc(a); out(lambda: g.draw(PARTS, '16:9')); out(lambda: g.draw(PARTS, '16:9')); n = a.draws; now[0] += 700; a.mode = 'ok'
    check(f'{m}：歇 10 分钟，之后自动恢复', n == 1 and g.draw(PARTS, '16:9') == b'PIC', n)

class R:
    status_code = 200; text = ''
    def json(self): return {'usageMetadata': {'priceCostUsd': .08}, 'candidates': [{'content': {'parts': [img(b'CMP')]}}]}
def anime(a, post=lambda *x, **k: R()):
    p = Planner('b', 't', log=lambda *x: None)
    return p, animator.Anime(p, None, 'b', 't', tempfile.mkdtemp(), lambda x: x, post=post, log=lambda *x: None, retry_s=0, account=a and acc(a), me='me')
p, an = anime(Agy()); check('主人的任务用自己的账号，记 $0', an._image(PARTS, '16:9', 'me') == (b'PIC', 0.0) and p.usage[-1]['account'] == 'gemini' and p.usage[-1]['usd'] == 0)
a = Agy(); p, an = anime(a); check('家里别人的任务走 Compass，不碰账号', an._image(PARTS, '16:9', 'u2') == (b'CMP', .08) and an._image(PARTS, '16:9') == (b'CMP', .08) and a.draws + a.usage == 0 and p.usage[-1]['account'] == 'compass')
a = Agy(left=0); p, an = anime(a); check('额度用完自动转 Compass', an._image(PARTS, '16:9', 'me') == (b'CMP', .08))
class No: status_code = 403; text = '<html>403'
_, an = anime(Agy(left=0), lambda *x, **k: No())
try: an._image(PARTS, '16:9', 'me'); m = ''
except PlanError as e: m = str(e)
check('两边都不行：两个原因都说', '额度用完' in m and 'Compass' in m, m)
need = lambda an, o: worker.Worker.needs_compass(NS(anime=an), dict(owner=o, params={}, tasks=[]), 'draw')
check('账号能画就不用先连 Compass；别人的、没额度的还是要', not need(anime(Agy())[1], 'me') and need(anime(Agy())[1], 'u2') and need(anime(Agy(left=0))[1], 'me') and need(anime(None)[1], 'me'))
sys.exit(bool(bad))

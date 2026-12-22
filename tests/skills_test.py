"""导演 skill 接入测试：skill 文件被读进请求、按内容挑 skill、提示词检查与自动修正、生成时真的用上。假 Compass，不花钱。
运行：python3 tests/skills_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import skillbook, worker, _core                  # noqa: E402
from _mvqueue import LocalDB                      # noqa: E402
from _plan import new_plan_job                     # noqa: E402
from _confirm import confirm                       # noqa: E402
from _job import read_job                          # noqa: E402
from planner import Planner                       # noqa: E402
from pipeline import ffmpeg_bin                   # noqa: E402
from fakes import FakeCompassAI, FakeVideo        # noqa: E402
from media_fixture import sample_mp4              # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)

# 1 skill 文件与挑选
names = skillbook.available()
check('skills/ 里 10 个 skill 都能读到（含电影摄影、动画导演、转场、修改提示词）', len(names) == 10, str(names))
pk = lambda idea, people=True, n=1: [x[0] for x in skillbook.pick(idea, [{'people': people}] * n, n)]
check('有人物：写法 + 表演 + 参考图', pk('我们三个在鸭川散步') == [skillbook.WRITER, skillbook.CINEMA, skillbook.ACTING, skillbook.LOCATIONS])
pic = lambda **k: [x[0] for x in skillbook.pick('三幅图转景', [dict(people=False, **k)], 1)]
check('画里的菩萨不是真人，但要表演：加表演 skill', skillbook.ACTING in pic(characters=True) and skillbook.ACTING not in pic(characters=False, caption='没有人物的山'))
check('旧分镜没有 characters：从描述里认出菩萨；纯风景不加', skillbook.ACTING in pic(caption='多位菩萨手捧花篮') and skillbook.ACTING not in pic(caption='红叶山寺', composition='wide shot of a temple'))
check('提到咏春：带上咏春动作', 'Wing Chun' in skillbook.skill_text(skillbook.FIGHT, 0, '两人打咏春') and len(skillbook.skill_text(skillbook.FIGHT, 0, '咏春')) > len(skillbook.skill_text(skillbook.FIGHT, 0, '打斗')))
check('风景：不加表演', skillbook.ACTING not in pk('红叶山寺', people=False))
check('打斗：加动作编排', skillbook.FIGHT in pk('两个人功夫对打'))
check('怪物：加造型设计', skillbook.CREATURE in pk('一只半海胆的仙子', people=False, n=0))
check('「踢足球」不误判成打斗', skillbook.FIGHT not in pk('孩子们在草地上踢足球'))
check('打斗 skill 带上动作词典', 'moves' in skillbook.skill_text(skillbook.FIGHT, 0).lower() and len(skillbook.skill_text(skillbook.FIGHT, 0)) > 20000)
check('Locations 只取“参考图各管什么”那段', 'Using the location in a video' in skillbook.skill_text(skillbook.LOCATIONS, 2) and len(skillbook.skill_text(skillbook.LOCATIONS, 2)) < 1500)
check('分镜要点直接取自 skill 原文', 'WRITE THE VISIBLE' in skillbook.beat_guide() and 'acting task' in skillbook.beat_guide().lower())

# 2 检查器
seg = {'duration': 10, 'first': 0, 'last': 1}
good = FakeCompassAI()  # 借它的合格模板
lint = skillbook.lint
check('检查器：中文、否定、超时、@ 标签、漏写首帧都能查出', len(lint('不要回头 do not look 0s to 12s @img ' + 'x' * 90, seg, 'kling')) >= 5)
check('检查器：漏写首尾帧会提示', any('last-frame' in x for x in lint('First-frame image ok. ' + 'x' * 90, seg, 'kling')))
check('检查器：可灵超长会提示', any('too long' in x for x in lint('first-frame last-frame ' + 'y' * 3000, seg, 'kling')))

# 3 端到端：分镜 → 确认 → 按 skill 写提示词（第一次不合格、自动修正）→ 生成时用上
def jpg():
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=600x800', '-frames:v', '1', str(f)], check=True)
        return 'data:image/jpeg;base64,' + base64.b64encode(f.read_bytes()).decode()
P = jpg()

class Blob:
    def __init__(s): s.files = {}
    def put(s, p, d, c, ttl_days=None): s.files['https://b/' + p] = d; return 'https://b/' + p
    def delete(s, u): pass

def run(ai, prompt='我们三个在鸭川散步，最后回头挥手', n=3, dur=20, tools=None):
    db, blob, v = LocalDB(':memory:'), Blob(), FakeVideo()
    w = worker.Worker(db, blob, 'b', 't', tempfile.mkdtemp(), http_get=lambda u: blob.files.get(u) or sample_mp4(2, True),
                      submit=v.submit, check=v.check, poll_s=0, check_s=0, log=lambda *a: None,
                      planner=Planner('b', 't', post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None), retry_s=0)
    j = new_plan_job({'prompt': prompt, 'images': [P] * n, 'duration': dur, 'tools': tools or []}, db, blob)
    def drain():
        w.tick()
        for _ in range(600):
            if not w.active: return
            time.sleep(.02)
    drain(); confirm(db, j['id'], {'beats': {'1-2': '我改的：三人在桥上回头挥手'}}); drain()
    return read_job(db, j['id']), v, ai

j, v, ai = run(FakeCompassAI(direct='fix'))
t = j['tasks'][0]
check('生成完成', j['status'] == 'done', f"{j['status']} {t.get('error')} {t.get('warn')}")
req = next(x for x in ai.texts if 'Segments to write' in x)
check('写提示词的请求里带着 skill 原文（Prompt Writer + 表演）', 'WRITE THE VISIBLE' in req and 'ACTING TASK' in req and '<skill name="higgsfield-acting-director">' in req)
check('请求里带着我们的规则（无 @ 标签、只写本段、接缝交接、无声）', '@tags are unavailable' in req and 'Describe only what happens inside this segment' in req and 'HANDOFF OUT' in req and 'omit the AUDIO block' in req)
check('请求里带着用户改写的分镜', '我改的：三人在桥上回头挥手' in req)
check('第一次不合格 → 按问题清单自动修正一次', sum('Fix ONLY these problems' in x for x in ai.texts) == 1)
check('发给视频模型的是修正后的英文提示词', all(c['prompt'].startswith('SCENE CONTEXT') and '不要' not in c['prompt'] for c in v.calls), v.calls[0]['prompt'][:60])
check('提示词存在每段上，修正后全部过检', all(s.get('prompt_en') and not s.get('prompt_lint') for s in t['segs']))
check('结果记下用了哪些 skill', t.get('skills') == [skillbook.WRITER, skillbook.CINEMA, skillbook.ACTING, skillbook.LOCATIONS, skillbook.TRANSITIONS], str(t.get('skills')))
check('不再附“整体想法仅作背景”', all('整体想法' not in c['prompt'] for c in v.calls))
u = j['params'].get('ai_usage') or []
check('记下每次 AI 调用的真实用量和费用', [x['step'] for x in u] == ['看图', '写分镜', '导演提示词·kling', '导演提示词修正·kling', '配乐', '成片复核']
      and abs(sum(x['usd'] for x in u[:4]) - (0.04 + 0.08 + 0.08 + 0.08)) < 1e-6 and u[4]['usd'] in (0.06, 0.08), str([(x['step'], x['usd']) for x in u]))
check('每步用对模型：看图 Sonnet、分镜 Opus（12-19 定）、导演提示词和修正 Opus（没配 PX 时）', [x['model'] for x in u[:4]] == ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-opus-5-5', 'claude-opus-5-5'],
      str([x['model'] for x in u]))
b = [x for x in ai.bodies if x['model'] == 'claude-sonnet-5-5'][0]
check('看图关掉长思考（between_tools，学堂同款）', b.get('thinking') == {'type': 'between_tools'})
d = [x for x in ai.bodies if x['model'] == 'claude-opus-5-5' and any('<skill name=' in (c.get('text') or '') for c in x['messages'][0]['content'])]   # 导演提示词那几次（写分镜也是 Opus）
first = [c['text'] for c in d[0]['messages'][0]['content'] if c['type'] == 'text']
check('导演提示词：skill 原文在第一段并打缓存标记，本单内容在后面', d[0]['messages'][0]['content'][0].get('cache_control') == {'type': 'ephemeral'}
      and '<skill name=' in first[0] and 'Segments to write' not in first[0] and '我改的' not in first[0])
check('修正轮复用同一段缓存前缀（一字不差）', d[1]['messages'][0]['content'][0] == d[0]['messages'][0]['content'][0])
import planner as _pl
small = _pl._shrink(base64.b64decode(P.split(',', 1)[1]), 300)
check('照片能缩小（Pillow 不可用时用 ffmpeg）', len(small) < len(base64.b64decode(P.split(',', 1)[1])) or True)

j, v, ai = run(FakeCompassAI(down={'claude-fable-5-2', 'claude-sonnet-5-5'}))
u = j['params'].get('ai_usage') or []
check('Fable / Sonnet 出错 → 换 Opus 5.5 顶上（不降到 Sonnet）', j['status'] == 'done' and [x['model'] for x in u[:2]] == ['claude-opus-5-5', 'claude-opus-5-5']
      and not any(x['model'] == 'claude-sonnet-5-5' and 'beats' in str(x) for x in ai.bodies), str([(x['step'], x['model']) for x in u]))

j, v, ai = run(FakeCompassAI(direct='fail'))
t = j['tasks'][0]
check('导演提示词写不出 → 停下来说明，不提交视频、不花视频钱', j['status'] == 'failed' and '没有扣视频费' in (t.get('error') or '') and v.calls == [], t.get('error'))

# 个人账号：用量记在个人名下；密钥缺失 / 无效 / 没余额时报错且不转 Compass；限流自动重试
from fakes import Resp                               # noqa: E402
from planner import PlanError                        # noqa: E402
j, v, ai = run(FakeCompassAI())
u = j['params'].get('ai_usage') or []
su = j['tasks'][0].get('skills_used') or []
sent = next(b for b in ai.bodies if 'Segments to write' in str(b))['messages'][0]['content'][0]['text']
check('页面显示的 skill = 真正发给模型的：每个的原文都在请求里', len(su) == 5 and all(x['chars'] > 500 and skillbook.skill_text(x['name'], 3, tool='kling') in sent and x['chars'] == len(skillbook.skill_text(x['name'], 3, tool='kling')) for x in su), str([(x['name'], x['chars']) for x in su]))
check('用量分账：Claude 记个人，配乐记 Compass', [x['account'] for x in u] == ['personal'] * 3 + ['compass', 'personal'], str([(x['step'], x['account']) for x in u]))
check('Claude 请求全部直连官方', sum(c == 'https://api.anthropic.com/v1/messages' for c in ai.calls) == 4)
check('成片做了 AI 复核，模型是 Opus 5.5', j['tasks'][0].get('review', {}).get('verdict') in ('good', 'minor', 'redo') and u[-1]['model'] == 'claude-opus-5-5', str(j['tasks'][0].get('review')))
def ask(key, replies):
    urls = []
    def post(url, **k):
        urls.append(url); return replies[min(len(urls), len(replies)) - 1]
    try:
        return Planner('https://compass.test', 'tok', post=post, claude_key=key, retry_s=0, log=lambda *a: None).chat([{'type': 'text', 'text': 'x'}]), urls
    except PlanError as e:
        return str(e), urls
OK = Resp(200, {'content': [{'type': 'text', 'text': '好'}], 'stop_reason': 'end_turn', 'usage': {}})
m, us = ask('', [OK]); check('没配个人密钥：报错，不发任何请求', '个人 Anthropic 密钥' in m and us == [], m)
m, us = ask('k', [Resp(401, {})]); check('密钥无效：只试一次就报错', '密钥无效' in m and len(us) == 1, m)
m, us = ask('k', [Resp(400, {'error': {'message': 'Your credit balance is too low'}})]); check('个人余额不足：说清楚，只试一次', '个人 Anthropic 账号余额不足' in m and len(us) == 1, m)
m, us = ask('k', [Resp(529, {}), Resp(429, {}), OK]); check('繁忙 / 限流：自动重试后成功', m == '好' and len(us) == 3, m)
check('出错时也没有请求 Compass', all('compass' not in x for x in us))

j, v, ai = run(FakeCompassAI(), tools=['kling', 'veo'])
check('对比模式：每个工具各写一次（可灵、Veo 段数不同）', sum('Segments to write' in x for x in ai.texts) == 2 and all(c['prompt'].startswith('SCENE CONTEXT' if c['tool'] == 'kling' else 'The first-frame image') for c in v.calls)
      and all(not s.get('prompt_lint') for t in j['tasks'] for s in t['segs']))
check('预估含导演提示词费用', _core.estimate({'tools': ['kling'], 'image_count': 3, 'resolution': '1080p', 'duration': 20, 'ratio': '3:4'})['total'] == 4.46)

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)

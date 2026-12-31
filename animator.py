"""动画故事的 Mac 端：写故事分镜 → 画场景和每一镜的分镜图 → 写英文动作提示词。由 worker.py 调用，状态和规则见 api/_anime.py。

- 写分镜：先列节拍、按节拍定镜头数；写完用 AI 核对用户故事里的每件事（谁、做什么、对谁）演出来没有，漏了带着漏项重写一次。
- 素材库以外的配角（别的狗、路人）写在每镜的 extras 里，画图和检查都算上他们。
- 角色长什么样，全靠素材库的定稿图当参考，不靠文字描述：每一镜都带上出场角色（穿这次衣服）的正面图、每个人的脸部特写（人多时拼成一张）、
  全家合照（只定身高）、这个场景的空镜，和上一镜的图（站位接得上）。
- 每张图画完让 AI 对着定稿图检查一次（少人 / 多人 / 衣服不对 / 眼镜 / 大小比例 / 手脚 / 不在动作中途 / 排成一排），有硬伤自动在这张上改一次；
  全部画完再前后对比一次（道具、站位），有硬伤也自动改一次。还有问题就写在卡片上，生成视频前拦一下，用户确认才继续。
- 选的视频模型都不收尾帧（Muse）就不画结束画面，结尾的姿势写进下一镜开头。
- 画图：Mac 主人自己的任务先用自己的 Gemini 账号（gemini_account.py），用不了就转 Compass（Nano Banana 3，同步返回，失败不扣费）；写故事和检查走个人 Claude。
"""
import base64, io, json, math, re, shutil, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
import skillbook
from gemini_account import MODEL as ACCOUNT_MODEL, AccountOut
from _anime import MAX_EXTRAS, MAX_ITEMS, MAX_VERSIONS, SFX, STYLES, UNCHECKED, VOICES, chosen, clean, ends_of, fit, items_in, missing_people, notes_for, shot_floor, wants_ends, _size
from sound import Sound
from maclib import to_jpeg
from _core import TOOLS
from planner import PlanError, _shrink, friendly_http, parse_json

IMAGE_MODEL = 'gemini-nano-banana-3'   # 走 Compass 时用（2026-12-31 从 2.1 换上来）
LOOK = {'C': 'hand-drawn 2D Japanese animated film look: clean thin warm-brown line art, flat watercolour-like shading, painted background',
        'A': 'refined 3D animated feature film rendering: soft global illumination, gentle subsurface skin, detailed but uncluttered sets'}
PARALLEL = 4
# 提示词里叫人「保持走路的姿势」，模型就真的定在原地（2026-12-20 Seedance《彩钻》第 4 镜：王珈 5 秒没动）
FROZEN = re.compile(r'\b(walking|running|striding|jogging|stepping|mid-?\s?(?:step|stride))\s+(?:\w+\s+)?(pose|position|stance)\b', re.I)
# 三个模型拍同一个剧本时各自的偏差（2026-12-20 逐 0.25 秒量动作量）：写提示词时先防着
HABITS = {'seedance': 'It tends to open almost frozen and squeeze the action into the last second. Give the mover a visible change of place right from the first frame, with speed words such as quick or swift.',
          'muse': 'It tends to creep towards the subject even when the shot is locked off. For a locked shot also say that at the last second the window edges, floor line and headroom sit exactly where they are in the first frame. For a backward move say that more of the room is visible at the end than at the start.',
          'kling': 'It tends to melt hands, ribbons and lids when several things are handled at once. Keep one hand-and-prop action per beat, and say where each piece of the prop rests afterwards.'}
HABITS['museapp'] = HABITS['muse']
CROSS = '和其他镜头对不上：'   # 前后对比查出来的问题都用这几个字开头，重新对比时先清掉旧的
NOCHECK = UNCHECKED   # 检查本身出错：算一处问题（提醒），不当通过
MAX_REFS = 14   # 画图模型一次最多收的参考图张数；超了就把脸部特写拼成一张
STAGING = ('STAGING: everybody is ALREADY IN THE MIDDLE of the movement that starts the action (weight shifted, a hand half way, a paw lifted), '
           'not standing still and waiting, and not already finished. Two or more characters are placed at different depths and angles, turned towards each other or towards what they are doing, '
           'never lined up in a row facing the camera like a group photo.')


REAL_TAIL = ('the REAL last frame of the previous shot (from the finished video). The film cuts from it straight to the frame you draw, in the same place and the same moment. '
             'Carry over from it: who stands on which side of the frame, which way each one faces, their pose, clothes and props, AND the sky, clouds, time of day, sun direction, brightness and background colours (these win over the SET plate). '
             'Do NOT copy its camera: use the shot size and camera of THIS shot, clearly closer, clearly wider or from a clearly different angle, on the same side of the action. Build the NEW frame that FRAME describes:')


def cast_line(s):
    """每段动作提示词最后都加这句（代码加，不靠模型记得写）：这一镜一共几个角色、都已经在第一帧里、没人再进来、谁都不会出现两次。
    2026-12-22：第一帧里牵柴犬的路人在远处很小，提示词却写他在近处对峙，Muse 在近处又造了一个，同一画面两个路人两只柴犬。"""
    n = len(s.get('who') or []) + len(s.get('extras') or [])
    if not n:
        return 'Nobody else appears in this shot: no people and no animals enter.'
    return (f'Exactly {n} character{"s" if n > 1 else ""} (people and animals together) in this whole shot, the same ones as in the first frame. '
            'Nobody new walks in, and nobody appears twice: anyone who is small or far away in the first frame walks or turns towards the action, a second copy never appears.')


class Anime:
    def __init__(self, planner, library, base, token, out, publish, post=requests.post, log=print, retry_s=5, account=None, me=''):
        """publish(路径)->给页面看的链接（7 天）。account：Mac 主人的 Gemini 账号（GeminiAccount；None = 不用）；me：主人的用户号。"""
        self.account, self.me = account, me
        self.planner, self.library, self.base, self.token = planner, library, base, token
        self.out, self.publish, self.post, self.log, self.retry_s = Path(out), publish, post, log, retry_s
        self.lock = threading.RLock()
        self.sound = Sound(base, token, library, post=lambda *a, **k: self.post(*a, **k), log=log, record=lambda *a: planner._record(*a), retry_s=retry_s)

    def dir(self, jid):
        d = self.out / 'anime' / jid; d.mkdir(parents=True, exist_ok=True)
        return d

    # ---------- 1 写故事 ----------
    @staticmethod
    def _scene_ask(p):
        """写分镜时怎么用素材库里现成的场景图。默认由 AI 按故事挑，不用用户动手。"""
        ros = p['roster']; show = lambda xs: chr(10).join(f"- {s['loc']}：{s['name']}" + (f"（{s['note'][:200]}）" if s.get('note') else '') for s in xs)
        if ros.get('scenes'):
            return '用户选好的场景（素材库里现成的图，locs 的 id 照抄 S1、S2…，name 照抄，desc 写这个场景里有什么；故事发生在这些地方，只有故事明显需要别的地方才另加 L1 等）：\n' + show(ros['scenes'])
        if p.get('scene_mode', 'auto') == 'auto' and ros.get('scene_pool'):
            return ('素材库里现成的场景（这家人自己住的地方和附近，已经画好，优先用；你来挑，不用问用户）：\n' + show(ros['scene_pool']) + """
挑场景的规则：
- 逐个地点对照上面的清单：对得上就用，locs 的 id 照抄 S 编号、name 照抄，desc 写图里有什么。一条片用 1–3 个。
- 故事没说在哪、或者只说「外面、楼下、散步、玩、遛狗、海边」，就从清单里挑最能让动作演开的，让时间和光线也合得上（傍晚的故事挑傍晚的图）。
- 故事写明了清单里没有的地方（例如学校、客厅、森林、太空），另写 L1，不要硬套；同一条片里 S 和 L 可以混用。
- frame 和 action 只能用那张图里真有的东西（台阶、栏杆、长椅、水池），不要凭空加大件。""")
        return ''

    def _draft(self, job, missing=()):
        """写一版分镜。missing：上一版漏掉的用户情节，这次必须演出来。"""
        p = job['params']; ros = p['roster']; dur = p['duration']
        lo, hi = max(1, math.ceil(dur / 6)), min(15, dur // 3)
        cast = '\n'.join(f'- {k}：可选衣服 {("、".join(c["outfits"]) or "（只有平常衣服）")}' for k, c in ros['chars'].items())
        if wants_ends(p):
            ends = '''- end 写这一镜**最后一刻**的静止画面，只在结果对故事要紧时写（东西被拿走、放下、藏起来，或身体姿势变化很大），同机位、同场景；一般三分之一以内的镜头需要，其余留空。有人在这一镜里走出画面、或者关键道具在这一镜中途才出现的，一定要写 end。
- end_who 写最后一刻还看得见的角色。中途走开、出门的人不要写进去，end 里也不要再写他。'''
        else:
            ends = '- 这次用的视频模型不收结束画面：end 一律留空、end_who 不写；这一镜结尾的姿势和位置，写进下一镜 frame 的开头（下一镜从那个姿势接着演）。'
        ask = f'''你是动画短片的编剧兼分镜师。把下面的故事写成一条正好 {dur} 秒的动画短片分镜，{p["ratio"]}，{STYLES[p["style_key"]]}画风。

故事：「{job["prompt"]}」
{("用户对上一版的意见：" + p["plan_note"]) if p.get("plan_note") else ""}

素材库里的角色（名字必须照抄；故事里的其他叫法要对应到这些名字，例如带姓、昵称、「全家」「女儿」「狗」）：
{cast}
{("素材库的角色里只让这些出场：" + "、".join(p["who"]) + "（故事里素材库以外的人和动物不受这条限制，照样写进 extras）") if p.get("who") else "谁出场由故事决定；故事说全家、所有人时每个角色都要出场。"}
{("角色固定特征：" + chr(10) + ros["notes"]) if ros.get("notes") else ""}
{self._scene_ask(p)}

先列节拍，再按节拍定镜头：
- beats：按故事的顺序，把用户故事里发生的每件事各写成一句（谁、做什么、对谁）。用户的情节优先：用户写到的人、动作和对象一件都不能少、不能换成别的；你只补让观众看得懂的开头和收尾。
- 镜头数按节拍定，不按时长平均切：一个节拍 1–2 个镜头，每镜 3–6 秒（快的反应镜头 3 秒），所有镜头加起来正好 {dur} 秒，大约 {lo}–{hi} 个镜头，最多 15 个。
- {dur} 秒放不下全部节拍时，不要删情节：照样写全，每镜压到 3 秒，并在 need_sec 写建议的总秒数；放得下 need_sec 写 0。

写法：
- 每个出场角色都要有自己的作用，不能只是站着。笑点要看得见，不靠台词解释。不要为了套「起因、升级、转折、反转」的模板改掉或冲淡用户写的事。
- 每镜一个主要动作；相邻两镜的景别要不同（远、中、近、特写交替）。同框 4 个以上角色的镜头不超过三分之一。
- who 只能写素材库里的角色。故事需要素材库以外的人或动物（别的狗、路人、店员、同学）时，写进这一镜的 extras：每个用一句外貌说明（例如「一只棕色柴犬」「穿蓝外套的路人」），同一个配角每一镜都用同一句说明，每镜最多 {MAX_EXTRAS} 个。不能因为素材库里没有，就把他们从故事里去掉。
- frame 写这一镜**开始那一刻**的静止画面：景别、每个出场角色（含配角）在哪、朝哪边、什么姿势和表情、关键道具的位置和数量。frame 里身体已经在做 action 开头的那个动作（重心已经移过去、手到一半），不要立正站好；两个以上的角色不要排成一排正对镜头，要有前后远近、互相看着或看着要做的事。action 按时间写接下来几秒发生什么：先有一点预备动作，再快速做出主要动作，最后停在一个看得清的姿势上；必须能从 frame 那个画面自然动起来。
- 左右站位前后要接得上：上一镜结尾谁在左、谁在右、朝哪边，下一镜开头保持一样，除非动作里写了谁走到了另一边。
- 人不能凭空消失：同一个场景里拍到全场的镜头（全景、远景），前面在场、没交代离开的人都要写进 who（可以在远处、小一点、背对镜头）。中景里上一镜还在、这一镜不拍的人（含配角），要在 frame 里写一句他们在哪（例如「爸爸妈妈在镜头外左边」「路人被挡在后面」），或者在上一镜 action 里写他们往哪边走出画面。近景、特写只拍一部分人没关系。
{ends}
- 要进门、出门的镜头：frame 里让他已经走到门口、身体正对门洞，中间没有家具挡着，一两步就能走出去；不要让他站在离门很远的前景里。
- 前后要连得上：上一镜留在桌上、地上的东西，下一镜同一个地方还要看得见就在 frame 里写出来；同一个人的鞋子、手里的东西，没有写换掉就一直一样。
- tone 写这句台词的语气（例如「惊慌，越说越小声」）。sfx 是音效，只能从这些里选：{"、".join([*SFX, *(k for k in ros.get("sfx") or {} if k not in SFX)])}；at 是从这一镜开头算的秒数，放在碰到、发现的那一下；每镜最多 2 个，多数镜头不用。
- fade 只在时间或地点跳跃时为 true（先黑一下再进来），其余 false。
- 角色只能做身体做得到的事；动物不说话、不像人一样用手。
- line 是字幕，最多 14 个字，写成「谁：说什么」；大约一半的镜头不需要，留空。line_at 是这句台词从这一镜开头算第几秒开口（数字，单位秒）：放在主要动作之后、说话的人已经入画站定之后，并留够说完的时间（配音每秒只说约 3 个字，带语气更慢；说完到这一镜结束至少留半秒，台词不能说到下一镜）。
- locs 是场景，尽量只用 1–2 个。desc 写清楚空场景里有什么家具、颜色、窗户和光从哪边来，不写人物。
- items 是最要紧的道具（故事围着它转、至少两镜看得见、长什么样不能变的），最多 {MAX_ITEMS} 样，没有就给空数组；会先给每样画一张定稿图，所以 desc 写清楚形状、颜色（每种颜色在哪）、材质、和孩子的手比有多大。name 用最短的叫法（例如「彩钻」），shots 里提到它时都用这个叫法。每一镜的 items 照抄 frame 里看得见的那几样的 name。
- props 写贯穿全片的道具长什么样（形状、颜色、数量），每一镜都会照着画。给动物吃的东西要安全（狗不能吃巧克力、葡萄、洋葱）。
- cast 给每个会说话的角色挑声音 voice（只能用这些键：{"、".join(f"{k}={v[2]}" for k, v in VOICES.items())}；不说话的、动物填空字符串；不同角色尽量用不同声音），how 用一句英文写这个人声音的年龄和性格；再给每个出场角色挑衣服：按故事的地点和季节从可选衣服里照抄一个名字；在学校就穿校服；没有合适的填空字符串（平常衣服）。
- 适合全家看，不出现受伤、危险模仿、品牌或现有动漫角色。

景别和镜头参考：
{skillbook.section(skillbook.load(skillbook.CINEMA), "1. Shot sizes tell the story")}

动画导演的做法：
{skillbook.sections(skillbook.ANIMATION, "1.", "2.", "3.", "6.", "8.")}

只输出 JSON：
{{"title": "片名", "style": "一句中文：画面色调和光线", "music_zh": "配乐一句中文", "music": "配乐英文描述，纯音乐", "props": "道具说明",
 "beats": ["谁做什么、对谁"], "need_sec": 0,
 "cast": [{{"name": "角色名", "outfit": "衣服名或空", "voice": "声音键或空", "how": "a shy eight-year-old girl"}}], "locs": [{{"id": "L1", "name": "客厅", "desc": "空场景描述"}}], "items": [{{"name": "彩钻", "desc": "长什么样、多大"}}],
 "shots": [{{"sec": 5, "loc": "L1", "who": ["角色名"], "extras": [], "frame": "开始那一刻的画面", "action": "接下来的动作", "cam": "景别；镜头怎么动", "line": "谁：台词，或空", "line_at": 2.5, "end": "", "end_who": ["角色名"], "items": ["彩钻"], "tone": "", "sfx": [{{"name": "叮", "at": 1.5}}], "fade": false}}]}}'''
        if missing:
            ask += '\n\n上一版漏掉了用户故事里的这些情节，这次必须在画面和动作里演出来（不能只靠台词交代，不能删）：\n' + '\n'.join('- ' + m for m in missing)
        err = None
        for k in range(2):
            try:
                d = parse_json(self.planner.chat([{'type': 'text', 'text': ask + (f'\n\n上次的回答有问题：{err}。请重写完整 JSON。' if err else '')}], max_tokens=26000, step='写分镜·动画'))
                return clean(d, ros)
            except (ValueError, TypeError, AttributeError) as e:   # 格式或内容不合规：带着原因再写一次
                err = str(e)[:200]
        raise PlanError(f'分镜没写成：{err}')

    @staticmethod
    def _element(e):
        return f'{e["who"]}{("对" + e["to"]) if e.get("to") else ""}：{e["does"]}'

    def _plot(self, job, sb, given=None):
        """情节核对：从用户的故事里抽出情节要素（谁、做什么、对谁），逐条看分镜演出来没有。given：上次抽好的清单，照它核对。
        返回 (要素清单, 漏掉的[「谁对谁：做什么」])；核对没做成返回 (None, None)。走订阅，不花钱。"""
        board = '\n'.join(f'第 {i + 1} 镜 出场：{"、".join(s["who"]) or "无"}' + (f'；配角：{"、".join(s["extras"])}' if s.get('extras') else '')
                          + f'；画面：{s["frame"]}；动作：{s["action"]}' + (f'；台词：{s["line"]}' if s['line'] else '') for i, s in enumerate(sb['shots']))
        if given:
            how = '1. 情节要素已经定好，不要改这份清单，照它逐条核对：\n' + '\n'.join('- ' + json.dumps(dict(who=e['who'], does=e['does'], to=e['to']), ensure_ascii=False) for e in given)
        else:
            how = '1. 从【故事】里抽出情节要素：用户写到的每件事，各写成 who（谁）、does（做什么）、to（对谁或对什么，没有就空字符串）。只抽用户写了的，不要自己加；最多 8 条。'
        note = job['params'].get('plan_note')
        ask = f'''情节核对：下面是用户的故事想法，和按它写的动画分镜。
{how}
2. 逐条看【分镜】：这件事有没有在某一镜的画面或动作里真正演出来。只在台词里提到的不算；做事的人或对象换成了别人、别的东西也不算（例如故事说和别的狗吵架，分镜里却没有另一只狗）。

【故事】{job["prompt"]}
{("用户对上一版的意见：" + note) if note else ""}

【分镜】
{board}

只输出 JSON：{{"elements": [{{"who": "谁", "does": "做什么", "to": "对谁，没有就空", "ok": true, "shots": [1]}}]}}，ok 表示演出来了，shots 写演出来的镜号。'''
        try:
            d = parse_json(self.planner.chat([{'type': 'text', 'text': ask}], max_tokens=2000, step='核对情节·动画'))
            els = [dict(who=str(e.get('who') or '').strip()[:20], does=str(e.get('does') or '').strip()[:80], to=str(e.get('to') or '').strip()[:30], ok=e.get('ok') is True,
                        shots=[int(n) for n in e.get('shots') or [] if str(n).isdigit()][:6]) for e in d['elements'] if isinstance(e, dict) and str(e.get('does') or '').strip()][:8]
            if not els:
                raise ValueError('没有抽出情节要素')
        except Exception as e:
            self.log('情节核对没做成', job['id'], str(e)[:120]); return None, None
        return els, [self._element(e) for e in els if not e['ok']]

    def _account(self, job, sb):
        """换镜时有人凭空不见：只改那几镜的画面和动作文字，把人写进来或交代去了哪（最多 1 次，走订阅不花钱）。没改好就用原来的，分镜页照样提醒。"""
        gone = missing_people(sb)
        if not gone:
            return sb
        ask = f'''下面是一部动画短片的分镜。有几镜换过去时，前面在场的人或动物没了交代，观众会觉得凭空消失：
{chr(10).join(f"- 第 {i + 1} 镜：{'、'.join(w)}" for i, w in gone)}
只改有关的镜头，每一处选最自然的一种：① 人还在场就写进这一镜的 who 和 frame（可以在远处、小一点、背对镜头）；② 这一镜的 frame 里加一句他们在哪（例如「爸爸妈妈在镜头外左边」）；③ 上一镜的 action 里写他们往哪边走出画面。
配角只用 ②③，不要写进 who。不要改剧情、台词、景别、镜头数和主要动作；同框 4 个以上角色的镜头不超过三分之一。
分镜：{json.dumps([dict(shot=i + 1, **{k: s.get(k) for k in ("who", "extras", "cam", "frame", "action")}) for i, s in enumerate(sb["shots"])], ensure_ascii=False)}
只输出 JSON：{{"shots": [{{"shot": 2, "who": ["角色名"], "frame": "改好的完整画面", "action": "改好的完整动作"}}]}}，只写改过的镜头。'''
        try:
            d = parse_json(self.planner.chat([{'type': 'text', 'text': ask}], max_tokens=6000, step='写分镜·交代去向')); fix = {int(x['shot']) - 1: x for x in d['shots']}
            new = clean(dict(sb, shots=[dict(s, **{k: fix[i][k] for k in ('who', 'frame', 'action') if fix.get(i, {}).get(k)}) for i, s in enumerate(sb['shots'])]), job['params']['roster'])
        except Exception as e:
            self.log('换镜时谁不见了，没改成', job['id'], str(e)[:120]); return sb
        n = lambda x: sum(len(w) for _, w in missing_people(x))
        return new if n(new) < n(sb) else sb

    def write(self, job):
        """写分镜 → 情节核对 → 漏了带着漏项重写一次（最多 1 次）→ 秒数凑到用户选的时长。还漏的写进 plot_missing，分镜页提示。"""
        p = job['params']; ros = p['roster']; dur = p['duration']
        sb = self._draft(job); els, miss = self._plot(job, sb)
        if miss:
            try:
                sb2 = self._draft(job, miss); els2, miss2 = self._plot(job, sb2, els)
            except Exception as e:   # 重写没成：第一版还能用，漏的照样提示
                self.log('带着漏掉的情节重写没成，用第一版', job['id'], str(e)[:120]); sb2, els2, miss2 = sb, els, miss
            if miss2 is None or len(miss2) <= len(miss):   # 重写的那版没变差就用它；核对没做成时沿用上一次的清单和漏项
                sb = sb2
                if miss2 is not None:
                    els, miss = els2, miss2
        sb = self._account(job, sb)
        sb = dict(sb, plot=els or [], plot_missing=miss or [])
        sb.pop('plot_unchecked', None)
        if els is None:
            sb['plot_unchecked'] = True
        secs, need = fit(sb['shots'], dur, lo=shot_floor(p.get('tools')))   # 已选模型（如 Muse 最短 4 秒）就按它的最短时长排
        sb['shots'] = [dict(s, sec=x) for s, x in zip(sb['shots'], secs)]
        said = int(sb.pop('need_sec', 0) or 0)   # 模型自己说放不下：只在镜头确实挤（平均不到 4 秒）时才信
        need = max(need or 0, said if dur / max(1, len(secs)) < 4 else 0)
        if need > dur:
            sb['need_sec'] = min(60, need)
        return clean(sb, ros)

    # ---------- 2 画图 ----------
    def mine(self, owner):
        """这个任务能不能用主人的 Gemini 账号：只有主人自己的才行。"""
        return bool(self.account and self.me and owner == self.me)

    def account_out(self, owner):
        """不能只靠 Gemini 账号画的原因；能就返回 ''。"""
        return self.account.out() if self.mine(owner) else '这个任务画图走 Compass'

    def _image(self, parts, ratio, owner=None):
        """返回 (图片字节, 花费)。主人自己的任务先用他的 Gemini 账号（不花钱），不行再走 Compass。
        Compass 连接出错、限流、5xx 重试；403 多半是没连公司网络，不重试。"""
        body = {'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': {'responseModalities': ['TEXT', 'IMAGE'], 'imageConfig': {'aspectRatio': ratio, 'imageSize': '2K'}}}
        err = no = ''
        if self.mine(owner):
            try:
                b = self.account.draw(parts, ratio)
                with self.lock:
                    self.planner._record('画分镜图', ACCOUNT_MODEL, 0, 0, 0.0, account='gemini')
                return b, 0.0
            except AccountOut as e:
                no = str(e); self.log('这张图转 Compass', no[:160])
        for i in range(3):
            if i:
                time.sleep(self.retry_s * i)
            try:
                r = self.post(f'{self.base}/models/{IMAGE_MODEL}:generateContent', headers={'Authorization': 'Bearer ' + self.token}, json=body, timeout=280)
            except requests.RequestException as e:
                err = f'连不上 Compass：{type(e).__name__}'; continue
            if r.status_code != 200:
                err = friendly_http(r.status_code, r.text)
                if r.status_code == 429 or r.status_code >= 500:
                    continue
                break
            d = r.json(); usd = float((d.get('usageMetadata') or {}).get('priceCostUsd') or 0)
            with self.lock:
                self.planner._record('画分镜图', IMAGE_MODEL, 0, 0, usd)
            for x in ((d.get('candidates') or [{}])[0].get('content') or {}).get('parts') or []:
                if x.get('inlineData') and not x.get('thought'):
                    return base64.b64decode(x['inlineData']['data']), usd
            err = '模型没有返回图片（' + str((d.get('candidates') or [{}])[0].get('finishReason') or '原因不明') + '）'
        raise PlanError(f'{no}；转 Compass 也没成：{err}' if no else err)

    def _ref(self, aid):
        return {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(self.library.photo(aid)).decode()}}

    @staticmethod
    def _inline(b):
        return {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(b).decode()}}

    def _keep(self, job, name, f, data, usd, note=''):
        """存一版：原图转成 1920 的 JPEG 留在 Mac 上，另发一份给页面看。"""
        d = self.dir(job['id']); raw = d / f'{name}.tmp'; raw.write_bytes(data)
        try:
            jpg = d / f'{job["id"]}_{name}_v{len(f["v"]) + 1}.jpg'; jpg.write_bytes(to_jpeg(raw, 1920, 2))
        finally:
            raw.unlink(missing_ok=True)
        f['v'].append(dict(local=str(jpg), url=self.publish(jpg), at=time.time(), usd=round(usd, 4), **({'note': note} if note else {})))
        f['pick'] = len(f['v']) - 1

    def _lib_plate(self, job, loc, f):
        """素材库「场景」里选好的图直接当空镜头，不花钱。"""
        self._keep(job, f'plate_{loc["id"]}', f, self.library.photo(loc['asset']), 0.0, '素材库场景')

    def _plate(self, job, loc, f):
        p = job['params']
        old = chosen(f); fix = f.get('note')
        parts = [{'text': f'''BACKGROUND PLATE for an animated family film, {LOOK[p["style_key"]]}. An EMPTY set: no people, no animals.
Place: {loc["desc"]}
Overall light and colour: {p["storyboard"]["style"]}
Wide establishing view at adult eye level, clear floor space in the middle for five characters to act, believable furniture scale for a 175 cm adult. Plain, uncluttered, no readable text, no logos, no split panels.'''
                  + (f'\nThe user asks for this change compared with the image below: {fix}. Keep everything else the same.' if fix and old else '')}]
        if fix and old:
            parts.append(self._inline(Path(old['local']).read_bytes()))
        b, usd = self._image(parts, p['ratio'], job.get('owner')); self._keep(job, f'plate_{loc["id"]}', f, b, usd, fix or '')

    def _item(self, job, it, f):
        """关键道具的定稿图：干净背景上只有这一样东西，后面每一镜都照着它画。"""
        p = job['params']; old = chosen(f); fix = f.get('note')
        parts = [{'text': f'''PROP DESIGN REFERENCE for an animated family film, {LOOK[p["style_key"]]}.
Exactly ONE object, centred, filling about half of the frame, three-quarter view, on a plain light warm-grey background with a soft contact shadow.
Object (Chinese): {it["name"]}: {it["desc"]}
Neutral soft light, so that its true colours and material read clearly. No people, hands, animals, other objects, text, labels, borders or split panels.'''
                  + (f'\nThe user asks for this change compared with the image below: {fix}. Keep everything else the same.' if fix and old else '')}]
        if fix and old:
            parts.append(self._inline(Path(old['local']).read_bytes()))
        b, usd = self._image(parts, '1:1', job.get('owner')); self._keep(job, f'item_{it["id"]}', f, b, usd, fix or '')

    @staticmethod
    def _item_refs(p, s, last=False):
        """这一镜看得见、而且定稿图已经画好的道具：[(道具, 图片路径)]。"""
        got = [(x, chosen((p.get('plates') or {}).get(x['id']))) for x in items_in(p['storyboard'], s, last)]
        return [(x, v['local']) for x, v in got if v and Path(v['local']).is_file()]

    @staticmethod
    def _staying(s):
        """结束那一刻的出场要求：(还在画面里的人, 已经离开的人)；旧分镜没有写，返回 (None, None)。"""
        w = s.get('end_who')
        return (w, [x for x in s['who'] if x not in w]) if isinstance(w, list) else (None, None)

    def _prev(self, job, i):
        """画第 i 镜时参考的上一镜：同一个场景、不是淡入跳过去的，用上一镜的结束画面（没有就用它的开始画面）。返回 (图片字节, 说明) 或 None。"""
        p = job['params']; shots = p['storyboard']['shots']
        if not i or shots[i]['loc'] != shots[i - 1]['loc'] or shots[i].get('fade'):
            return None
        rule = ('for continuity only: who stands on which side of the frame, which way each one faces, their pose, clothes and the props carry over into this frame unless FRAME says otherwise. '
                'Do not copy its camera or composition; build the NEW frame that FRAME describes:')
        e = chosen((p.get('ends') or {}).get(str(i - 1)))
        if e and Path(e['local']).is_file():
            return Path(e['local']).read_bytes(), f'PREVIOUS SHOT (closing frame of shot {i}, the moment it ended), {rule}'
        v = chosen(p['frames'][i - 1])
        if v and Path(v['local']).is_file():
            return Path(v['local']).read_bytes(), f'PREVIOUS SHOT (opening frame of shot {i}; its action happened after this), {rule}'
        return None

    @staticmethod
    def _sheet(pics):
        """几张脸部特写拼成一张（从左到右、一样高），参考图超过张数上限时用。用 ffmpeg 拼，不依赖图像库。"""
        import subprocess
        from pipeline import ffmpeg_bin
        with tempfile.TemporaryDirectory() as td:
            args = []
            for k, b in enumerate(pics):
                (Path(td) / f'{k}.img').write_bytes(b); args += ['-i', str(Path(td) / f'{k}.img')]
            fl = ''.join(f'[{k}:v]scale=-2:512,setsar=1,pad=iw+16:512:0:0:white[f{k}];' for k in range(len(pics)))
            fl += ''.join(f'[f{k}]' for k in range(len(pics))) + (f'hstack=inputs={len(pics)}[o]' if len(pics) > 1 else 'null[o]')
            out = Path(td) / 'sheet.jpg'
            r = subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', *args, '-filter_complex', fl, '-map', '[o]', '-frames:v', '1', '-q:v', '3', str(out)], capture_output=True, text=True, timeout=120)
            if r.returncode or not out.is_file():
                raise ValueError('脸部特写拼不起来：' + r.stderr[-200:])
            return out.read_bytes()

    def _shot_parts(self, job, i, fixes, base=None, last=False, prev=None, same=False, real=False):
        """real：prev 是上一镜视频真实的最后一帧，天空、光线、背景都照它（空镜头图的天空和光不一样，2026-12-22 真跑两次都被带偏）。
        base：在这张上一版上改（不再给场景图，免得又把它整张贴进去）。last：画的是这一镜的结束画面。
        prev：上一镜的图（字节，或 (字节, 说明)），站位、朝向接得上。same：base 就是要改的这一张（结束画面也是在它本身上改，不是从开始画面改过去）。"""
        p = job['params']; sb = p['storyboard']; s = sb['shots'][i]; ros = p['roster']; wear = {c['name']: c['outfit'] for c in sb['cast']}
        who = s['who']; extras = s.get('extras') or []; plate = chosen(p['plates'][s['loc']])
        stay, gone = self._staying(s) if last else (None, None); refs = self._item_refs(p, s, last)
        if stay is not None:
            who = stay
        n = len(who) + len(extras)
        named = ', '.join(who) if who else ''
        if extras:
            named = ', '.join(x for x in (named, 'plus extra characters who are NOT in the reference images (design them freely in the same drawing style; they must not look like any reference character): ' + '; '.join(extras)) if x)
        count = (f'only characters from this list, each at most ONCE: {named}. Anybody who has walked out of view by the end of the action is absent from this image' if last and stay is None and n
                 else f'exactly {n} in the frame, each appearing ONCE: {named or "none - no people and no animals"}')
        cont = ''
        prior = sb['shots'][i - 1] if i else None
        if not last and prior and prior['loc'] == s['loc'] and not s.get('fade') and not chosen((p.get('ends') or {}).get(str(i - 1))):
            cont = (f'\nCONTINUITY: the previous shot ended like this (Chinese): {prior["end"]}. This opening frame picks up from exactly that pose and those positions.' if prior.get('end')
                    else f'\nCONTINUITY: in the previous shot this happened (Chinese): {prior["action"]}. Start from where that left everybody.')
        head = f'''One single film frame (not a sheet, not a comic page) for an animated family film, {LOOK[p["style_key"]]}.
{f"It is the CLOSING FRAME of shot {i + 1}, the moment its action has finished." if last else f"It is the OPENING FRAME of shot {i + 1}; the next seconds will be animated from it."}

FRAME (Chinese): {s["end"] if last else s["frame"]}
{"WHAT HAS JUST HAPPENED" if last else "WHAT HAPPENS NEXT, for pose readiness only"}: {s["action"]}{cont}
SHOT SIZE AND CAMERA: {s["cam"]}. Compose for exactly this shot size.
PROPS used through the whole film: {sb["props"]}
LIGHT AND COLOUR: {"exactly the same sky, clouds, sun direction, brightness and colours as in the PREVIOUS SHOT image" if real else sb["style"]}

CHARACTERS: {count}. Nobody else, no reflections or pictures of extra people.
{"" if last else STAGING}
The reference images below are the approved final designs. Copy each character EXACTLY: face shape, eyes, glasses or no glasses, hairstyle and length, age, body build, clothes and shoes as in the reference. Only pose, expression and viewing angle change. Expressions stay natural and charming.
{("FIXED FEATURES (Chinese):" + chr(10) + notes_for(ros["notes"], who, list(ros["chars"]))) if ros.get("notes") and who else ""}
RELATIVE SIZE: follow the line-up reference: everybody keeps the same relative height as in it when standing on the same ground.
SET: {"the PREVIOUS SHOT image shows the place as it looks right now; keep its sky, buildings, plants and ground." if real else "the empty background plate shows this room from far away."} Build the frame from a NEW camera position inside the same place, as close as the shot size asks; do not paste the {"previous picture" if real else "plate"} behind the characters. Each piece of furniture in the plate exists ONCE in the world: the sofa, table or toy a character uses IS the one from the plate, so it never appears a second time in the background. Keep furniture design, colours, window side and light. For medium and close shots the characters fill most of the frame height and only part of the room is visible.
COUNT props exactly as written.{chr(10) + 'KEY PROPS: the PROP reference images are the approved designs. Wherever FRAME shows such a prop, copy its shape, colour pattern and material exactly and keep its size relative to a hand; draw it only where FRAME puts it.' if refs else ''}
Correct anatomy, five fingers, paws on animals. No text, letters, captions, watermarks, borders or split panels.'''
        if base and last and not same:
            head += '\n\nEDIT TASK: the image marked PREVIOUS VERSION is the opening frame of this same shot. Keep its camera, set, light and drawing style, and change this:\n' + '\n'.join('- ' + x for x in fixes + ([f'{", ".join(gone)} left the room during the shot: remove them completely and show the empty set behind them'] if gone else []))
        elif base:
            head += '\n\nEDIT TASK: the image marked PREVIOUS VERSION is this same frame. Change what this list asks for, including pose, position or staging when it names them; everything the list does not mention (composition, camera, people, poses, colours, line work) stays as it is:\n' + '\n'.join('- ' + x for x in fixes)
        elif fixes:
            head += '\n\nTHE PREVIOUS ATTEMPT HAD THESE PROBLEMS, fix them:\n' + '\n'.join('- ' + x for x in fixes)
        parts = [{'text': head}]
        if base:
            parts += [{'text': 'PREVIOUS VERSION, edit this image:'}, self._inline(base)]
        elif real and plate and _size(s) in ('全景', '远景'):
            parts += [{'text': 'SET LAYOUT ONLY (where things stand; its sky, sun and colours are from another time of day, do not use them):'}, self._inline(Path(plate['local']).read_bytes())]
        elif plate and not real:
            parts += [{'text': 'SET (empty background plate):'}, self._inline(Path(plate['local']).read_bytes())]
        if prev:
            b, label = prev if isinstance(prev, tuple) else (prev, f'PREVIOUS SHOT (shot {i}), for continuity only: who stands on which side, facing which way, pose, clothes and props carry over unless FRAME says otherwise; build the NEW frame that FRAME describes:')
            parts += [{'text': label}, self._inline(b)]
        for x, f in refs:
            parts += [{'text': f'PROP {x["name"]}, approved design:'}, self._inline(Path(f).read_bytes())]
        faces = []
        for w in who:
            c = ros['chars'][w]; o = wear.get(w)
            parts += [{'text': f'CHARACTER {w}, full body in the clothes for this film:'}, self._ref(c['outfits'].get(o) or c['front'])]
            if c.get('face') or c.get('side'):   # 每个出场的人都给脸（以前超过 3 人就不给，人多的镜头最容易认不出是谁）
                faces.append((w, c.get('face') or c['side'], 'face from the front, three-quarter and side' if c.get('face') else 'side view'))
        lineup = n >= 2 and len(who) >= 2 and ros.get('lineup')
        used = sum(1 for x in parts if 'inlineData' in x) + (1 if lineup else 0)
        if used + len(faces) <= MAX_REFS:
            for w, aid, what in faces:
                parts += [{'text': f'CHARACTER {w}, {what}:'}, self._ref(aid)]
        elif faces:
            try:
                parts += [{'text': f'FACES of the characters, one per character, left to right: {", ".join(w for w, _, _ in faces)}. Copy each face exactly:'}, self._inline(self._sheet([self.library.photo(a) for _, a, _ in faces]))]
            except Exception as e:   # 拼不成就按顺序给到上限为止
                self.log('脸部特写拼图没做成', job['id'], str(e)[:120])
                for w, aid, what in faces[:max(0, MAX_REFS - used)]:
                    parts += [{'text': f'CHARACTER {w}, {what}:'}, self._ref(aid)]
        if lineup:
            parts += [{'text': 'LINE-UP, for relative height and size ONLY. Do NOT copy its arrangement, poses or clothes: the characters in this frame are not a row facing the camera; stage them as FRAME describes:'}, self._ref(ros['lineup'])]
        return parts

    def _check(self, job, i, data, last=False):
        """对着定稿图看这一镜有没有硬伤。last：看的是结束画面，中途离开的人本来就不该在。返回 [问题]；检查本身没做成返回 None（调用的地方记成一处问题）。"""
        p = job['params']; s = p['storyboard']['shots'][i]; ros = p['roster']; wear = {c['name']: c['outfit'] for c in p['storyboard']['cast']}
        img = lambda b, e: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, e)).decode()}}
        stay, gone = self._staying(s) if last else (None, None); who = s['who'] if stay is None else stay; refs = self._item_refs(p, s, last); extras = s.get('extras') or []
        cast = f'应该出场的角色：{"、".join(who) or "没有人和动物"}（每个只出现一次）。'
        if gone:
            cast += f'{"、".join(gone)}在这一镜里已经离开，不该再出现；还在画面里就是硬伤。'
        elif last and stay is None:
            cast = f'这是这一镜最后一刻的画面。开始时在场的角色：{"、".join(who) or "没有"}；中间发生了：{s["action"]}。按这段动作和画面要求判断最后谁还在：已经走出画面、出门的人不在是对的，不算少人，还在反而是硬伤；其余的人每个出现一次。'
        if extras:
            cast += f'另有素材库以外的配角：{"、".join(extras)}（没有定稿图，长相按这句说明就行；要有，而且每个只出现一次，不算多人）。'
        pose = '' if last else (f'这是这一镜开始的那一刻，接下来的动作是：{s["action"]}。另外两种也算硬伤：姿势不在动作中途（应该是这段动作开头的那一瞬，重心已经移过去、手已经抬到一半；'
                                '立正站好等着、或者动作已经做完都不对）；两个以上的角色排成一排正对镜头（像拍合影），而画面要求里没有这样写。')
        c = [{'type': 'text', 'text': f'''核对一张动画分镜图。{cast}画面要求：{s["end"] if last else s["frame"]}
先看每个角色的定稿图，再看【分镜图】。只报明显的硬伤：少了或多了角色、同一角色出现两次、认不出是谁（脸、发型、眼镜和定稿不符）、衣服明显不对、身高比例明显不对、手脚或身体畸形、同一件家具或道具重复出现（例如两张沙发、两张茶几）、道具数量不对、画面要求里有的关键道具和【道具定稿】的形状或颜色明显不同、景别明显不对（要求中景近景却画成很小的人）、画成了多格或拼图、有乱码文字、关键动作和要求相反。{pose}镜头里只露出一部分身体是正常的。'''}]
        for x, f in refs:
            c += [{'type': 'text', 'text': f'【道具定稿 {x["name"]}】'}, img(Path(f).read_bytes(), 512)]
        for w in who:
            x = ros['chars'][w]
            c += [{'type': 'text', 'text': f'【{w} 定稿】'}, img(self.library.photo(x['outfits'].get(wear.get(w)) or x['front']), 640)]
        if len(who) >= 2 and ros.get('lineup'):
            c += [{'type': 'text', 'text': '【身高对比】（只看身高，不是站位要求）'}, img(self.library.photo(ros['lineup']), 768)]
        start = chosen(p['frames'][i]) if last else None
        if start and Path(start['local']).is_file():
            c += [{'type': 'text', 'text': f'【同一镜的开始画面】（这几秒里发生了：{s["action"]}。动作里要走动、换地方、换姿势的角色，如果在结束画面里位置和姿势跟这张几乎一样，就是硬伤：照着拍他会从头到尾定在原地。动作没提到要动的人不算）'}, img(Path(start['local']).read_bytes(), 768)]
        c += [{'type': 'text', 'text': '【分镜图】'}, img(data, 1280), {'type': 'text', 'text': '只输出 JSON：{"problems": ["一句话写清楚哪个角色、哪里不对、应该怎样"]}，没有硬伤就给空数组，最多 4 条。'}]
        try:
            d = parse_json(self.planner.chat(c, max_tokens=1500, step='看图·分镜图'))
            return [str(x).strip()[:160] for x in d.get('problems') or [] if str(x).strip()][:4]
        except Exception as e:
            self.log('分镜图检查没做成', job['id'], i + 1, str(e)[:120]); return None

    def _look(self, job, i, b, last):
        """画好的图检查一遍：返回 (问题, 检查出错没有)。检查出错记成一处问题，不当通过。"""
        tmp = self.dir(job['id']) / f'check_{"e" if last else ""}{i + 1}_{threading.get_ident()}.tmp'; tmp.write_bytes(b)
        try:
            bad = self._check(job, i, to_jpeg(tmp, 1280, 3), last)
        finally:
            tmp.unlink(missing_ok=True)
        return ([NOCHECK], True) if bad is None else (bad, False)

    def _save_version(self, job, name, f, b, usd, bad, off, save):
        with self.lock:
            self._keep(job, name, f, b, usd, f.get('note') or ''); f['v'][-1].update(problems=bad, **({'unchecked': True} if off else {})); save()

    def _shot(self, job, i, f, save):
        """画开始画面：有硬伤就在刚画的这张上改一次（不是从头再画），用问题少的那张。"""
        fixes = [f['note']] if f.get('note') else []; first = len(f['v']); base = Path(chosen(f)['local']).read_bytes() if f.get('touch') and chosen(f) else None
        prev = None if base else self._prev(job, i)
        for k in range(2):
            b, usd = self._image(self._shot_parts(job, i, fixes, base, prev=prev), job['params']['ratio'], job.get('owner'))
            bad, off = self._look(job, i, b, False)
            self._save_version(job, f'shot_{i + 1:02d}', f, b, usd, bad, off, save)
            if off or not bad or k or len(f['v']) >= MAX_VERSIONS:
                break
            fixes = fixes + bad; base = b
        f['pick'] = min(range(first, len(f['v'])), key=lambda n: (len(f['v'][n].get('problems') or []), -n))   # 这次画的两版里用问题少的那张

    def _end(self, job, i, f, save):
        """结束画面：在开始画面上改姿势，同机位、同场景、同样的人；有硬伤再在这张结束画面上改一次。"""
        p = job['params']; s = p['storyboard']['shots'][i]; start = Path(chosen(p['frames'][i])['local']).read_bytes()
        fixes = [f['note']] if f.get('note') else []; first = len(f['v'])
        want = [f'This is the LAST frame of the same shot, {s["sec"]} seconds later. Move the characters and props to this final pose (Chinese): {s["end"]}', f'What happened in between (Chinese): {s["action"]}', 'Camera, set, light, clothes and drawing style stay exactly as in the image; anything not mentioned stays where it is'] + fixes
        base, same = start, False
        for k in range(2):
            b, usd = self._image(self._shot_parts(job, i, want, base, last=True, same=same), p['ratio'], job.get('owner'))
            bad, off = self._look(job, i, b, True)
            self._save_version(job, f'end_{i + 1:02d}', f, b, usd, bad, off, save)
            if off or not bad or k or len(f['v']) >= MAX_VERSIONS:
                break
            want, base, same = fixes + bad, b, True
        f['pick'] = min(range(first, len(f['v'])), key=lambda n: (len(f['v'][n].get('problems') or []), -n))

    def _fix(self, job, i, last, f, problems, save):
        """前后对比查出来的硬伤：在现在用的这张上带着问题改一次，再单张检查一遍。改出来的问题更多就还用原来那张。"""
        old = chosen(f); p = job['params']
        fixes = [x[len(CROSS):] if x.startswith(CROSS) else x for x in problems]
        b, usd = self._image(self._shot_parts(job, i, fixes, Path(old['local']).read_bytes(), last=last, prev=None if last else self._prev(job, i), same=True), p['ratio'], job.get('owner'))
        bad, off = self._look(job, i, b, last); keep = f['pick']
        self._save_version(job, f'{"end" if last else "shot"}_{i + 1:02d}', f, b, usd, bad, off, save)
        own = lambda v: [x for x in v.get('problems') or [] if not x.startswith(CROSS)]
        if len(own(f['v'][-1])) > len(own(old)):
            f['pick'] = keep

    def compare(self, job):
        """所有分镜图画完以后放在一起看一遍：单张都对、连起来却穿帮的（道具变色变大小、鞋子时有时无、桌上的东西不见了、
        上一镜结尾在左边的人下一镜开头跑到右边）。查到的记在那一张的 problems 里；返回 [((第几镜, 是否结束画面), 问题)]，没做成返回 None 并只记日志。"""
        p = job['params']; sb = p['storyboard']; ends = dict(ends_of(p)); shots = sb['shots']
        cells = [(i, e, v) for i, f in enumerate(p['frames']) for e, v in ((False, chosen(f)), (True, ends.get(i))) if v and Path(v['local']).is_file()]
        if len(cells) < 2:
            return []
        img = lambda f, e: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(Path(f).read_bytes(), e)).decode()}}
        line = lambda i, s: (f'- 第 {i + 1} 镜' + (f'（换了场景{"，从黑里进来" if s.get("fade") else ""}）' if i and (s['loc'] != shots[i - 1]['loc'] or s.get('fade')) else '')
                             + f'：{s["frame"]} → {s["action"]}' + (f' → 最后：{s["end"]}' if s.get('end') else '') + ('' if i in ends else '（没有结束画面，结尾按这段动作的文字算）'))
        c = [{'type': 'text', 'text': f'''下面是同一部动画短片按顺序排好的分镜图。把它们放在一起对比，只找【前后不一致】的穿帮：
- 同一样道具的颜色、形状、大小（和手、嘴、桌子比）在不同镜头里明显不一样，或者和【道具定稿】不一样；
- 放在桌上、地上的东西，剧情里没有人拿走，后面拍到同一个地方却不见了；或者凭空多出来；
- 同一个人的鞋子、眼镜、衣服、发型时有时无或变了样；
- 家具、门窗的样子前后对不上；
- 相邻两镜接不上：第 N 镜的结尾（有结束画面看结束画面；没有就按文字写的动作结尾）和第 N+1 镜的开始画面，同一个人在画面里的左右位置、朝向、姿势（站、坐、趴，手里拿着什么）要接得上。动作里写了谁走到另一边、换了场景、从黑里进来的不算；景别远近不同不算。
剧情本来就写了的变化（打开、拿走、戴上）不算；这个镜头没拍到那个地方不算；看不清的不写；画得好不好不用评。
道具说明：{sb["props"]}
每一镜：
{chr(10).join(line(i, s) for i, s in enumerate(shots))}'''}]
        for x in sb.get('items') or []:
            v = chosen(p['plates'].get(x['id']))
            if v and Path(v['local']).is_file():
                c += [{'type': 'text', 'text': f'【道具定稿 {x["name"]}】'}, img(v['local'], 512)]
        for i, e, v in cells:
            c += [{'type': 'text', 'text': f'【第 {i + 1} 镜{" 结束画面" if e else ""}】'}, img(v['local'], 1024)]
        c.append({'type': 'text', 'text': '只输出 JSON：{"issues": [{"shot": 3, "end": false, "problem": "一句话：什么东西或谁、和第几镜比哪里不一样、这一张应该改成怎样"}]}。shot 写该改的那一张（少数服从多数；有道具定稿以定稿为准；站位接不上的改后一镜的开始画面），end 表示是不是结束画面。没有就给空数组，最多 8 条。'})
        try:
            d = parse_json(self.planner.chat(c, max_tokens=3000, step='看图·前后对比')); got = d.get('issues') or []
            found = [((int(x['shot']) - 1, bool(x.get('end'))), CROSS + str(x['problem']).strip()[:160]) for x in got if isinstance(x, dict) and str(x.get('shot', '')).isdigit() and str(x.get('problem') or '').strip()][:8]
        except Exception as e:
            self.log('前后对比没做成', job['id'], str(e)[:160]); return None
        have = {(i, e) for i, e, _ in cells}; found = [x for x in found if x[0] in have]
        with self.lock:
            for i, e, v in cells:
                v['problems'] = [x for x in v.get('problems') or [] if not x.startswith(CROSS)] + [t for k, t in found if k == (i, e)]
        self.log('前后对比', job['id'], f'{len(found)} 处对不上')
        return found

    # ---------- 动态样片 ----------
    def voices(self, job, secs=None, voice=True):
        """每一镜的台词和音效文件。"""
        p = job['params']
        return self.sound.cues(p['storyboard'], self.dir(job['id']) / 'sound', p['roster'].get('sfx'), secs, voice)

    def animatic(self, job):
        """分镜图按时间排好 + 简单推拉镜头 + 台词、音效、音乐、字幕。不用视频模型。音乐留着，正式成片直接用同一首。"""
        from finishing import finish_plain
        from pipeline import _run, mix_music, probe
        p = job['params']; sb = p['storyboard']; ends = dict(ends_of(p)); W, H = (1280, 720) if p['ratio'] == '16:9' else (720, 1280)
        cues, errs = self.voices(job); d = self.dir(job['id'])
        music = next((f for f in self.out.glob(f'{job["id"]}_music.*') if f.suffix != '.mp4'), None)
        if not music:
            try:
                b, ext = self.planner.music(sb.get('music') or 'playful light orchestral strings, pizzicato', sum(s['sec'] for s in sb['shots']))
                music = self.out / f'{job["id"]}_music.{ext}'; music.write_bytes(b)
            except Exception as e:
                errs.append(f'配乐没做成：{str(e)[:60]}')
        with tempfile.TemporaryDirectory() as td:
            td = Path(td); args, fl = [], []; n = 0; cat = ''
            for i, (s, f) in enumerate(zip(sb['shots'], p['frames'])):
                parts = [(chosen(f)['local'], s['sec'])] if i not in ends else [(chosen(f)['local'], s['sec'] * .6), (ends[i]['local'], s['sec'] * .4)]
                cam = s['cam']; z = '1+0.06*on/{k}' if '推' in cam else '1.06-0.06*on/{k}' if '拉' in cam else '1'
                for src, t in parts:
                    k = max(1, round(t * 24)); args += ['-i', str(src)]
                    fl.append(f"[{n}:v]scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},zoompan=z='{z.format(k=k)}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={k}:s={W}x{H}:fps=24,setsar=1,format=yuv420p[v{n}]"); cat += f'[v{n}]'; n += 1
            _run([*args, '-filter_complex', ';'.join(fl) + f';{cat}concat=n={n}:v=1:a=0[o]', '-map', '[o]', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', str(td / 'a.mp4')])
            cur = td / 'a.mp4'
            if music:
                mix_music(cur, music.read_bytes(), music.suffix[1:], td / 'b.mp4'); cur = td / 'b.mp4'
            edges = []; at = 0
            for s in sb['shots'][:-1]:
                at += s['sec']; edges.append(at)
            out = d / f'{job["id"]}_animatic.mp4'
            finish_plain(cur, out, edges, dict(subs=[s['line'] for s in sb['shots']], cues=cues, title=sb['title'], fades=[i for i, s in enumerate(sb['shots']) if s.get('fade')]), edge=1280, crf=23)
        p['animatic'] = dict(url=self.publish(out), at=time.time(), dur=round(probe(out)['dur'], 1), warn='；'.join(errs[:4]))
        self.log('动态样片做好', job['id'], p['animatic']['dur'], errs)

    def draw(self, job, save_all):
        """画所有 status=todo 的场景和镜头。每画好一张就存一次，页面能看到进度；重启后接着画没画完的。"""
        p = job['params']; sb = p['storyboard']
        def save():
            with self.lock:
                p['ai_usage'] = p.get('ai_usage', []) + self.planner.take_usage(); save_all(job)
        def run(what, f, fn):
            with self.lock:
                f.update(status='drawing', error=None); save()
            try:
                fn(); st = dict(status='done', error=None, note='')
            except Exception as e:
                st = dict(status='done' if chosen(f) else 'failed', error=str(e)[:200]); self.log('分镜图没画成', job['id'], what, str(e)[:160])
            with self.lock:
                f.update(st); save()
        if p.get('want') == 'animatic':
            err = None
            try:
                self.animatic(job)
            except Exception as e:
                err = f'动态样片没做成：{str(e)[:200]}'; self.log(err, job['id'])
            p.pop('want', None); job.update(status='drawn', error=err); save(); return
        for loc in sb['locs']:
            f = p['plates'].setdefault(loc['id'], dict(v=[], pick=0, status='todo'))
            if f['status'] in ('todo', 'drawing'):
                run(loc['name'], f, (lambda: self._lib_plate(job, loc, f)) if loc.get('asset') and not f['v'] else (lambda: self._plate(job, loc, f)))
        things = [(it, p['plates'].setdefault(it['id'], dict(v=[], pick=0, status='todo'))) for it in sb.get('items') or []]
        with ThreadPoolExecutor(PARALLEL) as ex:   # 道具定稿图要在镜头之前画好；没画成不拦镜头，只是少一张参考
            list(ex.map(lambda x: run(x[0]['name'], x[1], lambda: self._item(job, *x)), [x for x in things if x[1]['status'] in ('todo', 'drawing')]))
        bad = [x['id'] for x in sb['locs'] if not chosen(p['plates'][x['id']])]
        todo = [i for i, f in enumerate(p['frames']) if f['status'] in ('todo', 'drawing')]
        for i in [i for i in todo if sb['shots'][i]['loc'] in bad]:   # 场景都没画出来（多半是没连公司网络），不再一张张去试
            f = p['frames'][i]; f.update(status='done' if chosen(f) else 'failed', error='场景没画出来：' + str(p['plates'][sb['shots'][i]['loc']].get('error'))); todo.remove(i)
        def chain(ks):   # 同一个场景里连着的几镜按顺序画：画下一镜时参考上一镜（有结束画面用结束画面），站位才接得上
            for k in ks:
                if k in todo:
                    run(f'第 {k + 1} 镜', p['frames'][k], lambda: self._shot(job, k, p['frames'][k], save))
                e = (p.get('ends') or {}).get(str(k))
                if e and e['status'] in ('todo', 'drawing') and chosen(p['frames'][k]):
                    run(f'第 {k + 1} 镜结束画面', e, lambda: self._end(job, k, e, save))
        chains = []
        for k, s in enumerate(sb['shots']):
            if chains and s['loc'] == sb['shots'][k - 1]['loc'] and not s.get('fade'):
                chains[-1].append(k)
            else:
                chains.append([k])
        with ThreadPoolExecutor(PARALLEL) as ex:   # 不同场景的几段同时画
            list(ex.map(chain, chains))
        found = self.compare(job)
        if found:   # 前后对比有硬伤：每张在原图上带着问题改一次，再对比一次；还不对的留在图上，生成视频前拦一下
            for (i, e), _ in dict(found).items():
                f = p['ends'][str(i)] if e else p['frames'][i]
                if len(f['v']) < MAX_VERSIONS:
                    run(f'第 {i + 1} 镜{"结束画面" if e else ""}（前后对比后修改）', f, lambda: self._fix(job, i, e, f, [t for k, t in found if k == (i, e)], save))
            self.compare(job)
        left = [i + 1 for i, f in enumerate(p['frames']) if not chosen(f)]
        hidden = [x for f in list(p['frames']) + list(p['plates'].values()) + list((p.get('ends') or {}).values()) for x in f['v'] if not x.get('url')]
        err = f'第 {"、".join(map(str, left))} 镜没画出来；点「重画」再试' if left else None
        if hidden:
            err = '；'.join(x for x in (err, f'有 {len(hidden)} 张图已经画好，但传不到手机上（手机用的存储出了问题），图都在家里的 Mac 上') if x)
        job.update(status='drawn', error=err); save()

    def chain(self, job, t, s, video, images):
        """用上一镜视频真实的最后一帧，重画这一镜的开头，再照新图重写这一镜的动作提示词（2026-12-22 对比过：站位、朝向接得上）。
        原来画好的分镜图不动，结果记在 s['chain_frame']；新图的硬伤比原图多就不用它。会直接改 images 里这一镜的图。"""
        from pipeline import last_frame
        i = s['i']; tail = (last_frame(video), REAL_TAIL); f = dict(v=[], pick=0); fixes, base, ratio = [], None, job['params']['ratio']
        for k in range(2):
            b, usd = self._image(self._shot_parts(job, i, fixes, base, prev=tail, real=True), ratio, job.get('owner'))
            bad, off = self._look(job, i, b, False)
            self._save_version(job, f'chain_{i + 1:02d}', f, b, usd, bad, off, lambda: None)
            if off or not bad:
                break
            fixes, base = bad, b
        v = min(f['v'], key=lambda x: len(x.get('problems') or [])); own = [x for x in chosen(job['params']['frames'][i]).get('problems') or [] if not x.startswith(CROSS)]
        got = dict(local=v['local'], url=v['url'], usd=round(sum(x['usd'] for x in f['v']), 4), problems=v.get('problems') or [])
        if len(got['problems']) > len(own):
            s['chain_frame'] = dict(got, used=False, why='重画的开头问题更多，用原来的分镜图'); self.log('接上一镜的开头没用', job['id'], i + 1, got['problems'][:2]); return
        new = list(images); new[s['first']] = Path(v['local']).read_bytes()
        s2 = dict(s); s2.pop('end_ok', None); t2 = dict(t, segs=[s2 if x is s else x for x in t['segs']])
        self.vet_ends(job, t2, lambda k: new[k] if k < len(new) else None, {i})   # 开头换了，结束画面要重新核一次
        try:
            self.direct(job, t2, new, only=i)
        except PlanError as e:   # 真跑遇到过：回答里漏了这一镜，再写一次
            self.log('接上一镜的提示词没写成，再写一次', job['id'], i + 1, str(e)[:120]); self.direct(job, t2, new, only=i)
        if s2.get('end_dropped') and not s.get('end_dropped'):
            t['warn'] = t2['warn']
        s.update({k: s2[k] for k in ('prompt_en', 'last', 'end_ok', 'end_dropped') if k in s2}, chain_frame=dict(got, used=True))
        images[s['first']] = new[s['first']]
        self.log('用上一镜真实结尾重画了开头', job['id'], i + 1)

    # ---------- 3 生成视频前 ----------
    def images(self, job):
        out = []
        for i, f in enumerate(job['params']['frames']):
            v = chosen(f); q = Path(v['local']) if v else None
            if not q or not q.is_file():
                raise ValueError(f'第 {i + 1} 镜的分镜图不在这台 Mac 上了，请重画')
            out.append(q.read_bytes())
        return out + [Path(v['local']).read_bytes() for _, v in ends_of(job['params'])]

    def vet_ends(self, job, t, photo, only=None):
        """花视频的钱之前，再核一次每镜的结束画面：会收结束画面的模型必须落在那张图上，图和剧本矛盾时改文字没用。
        对不上的这次不用它，改成只靠文字描述，并写进提醒。photo(k)->第 k 张图的字节或 None；only：只核这几段（重做时）。
        检查本身没做成就照旧用。走订阅，不花钱。"""
        sb = job['params']['storyboard']; shots = sb['shots']
        todo = [s for k, s in enumerate(t['segs']) if type(s.get('last')) is int and not s.get('end_ok') and (only is None or k in only) and s['i'] < len(shots)]
        img = lambda b: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, 1024)).decode()}}
        def one(s):
            x = shots[s['i']]; a, b = photo(s['first']), photo(s['last']); gone = self._staying(x)[1]
            if not a or not b:
                return
            try:
                d = parse_json(self.planner.chat([{'type': 'text', 'text': f'''视频模型会从【首图】开始、必须正好停在【尾图】上，中间 {s["duration"]} 秒。判断照这两张图能不能拍出剧本的动作。
出场角色：{"、".join(x["who"]) or "无"}
剧本动作：{x["action"]}
剧本写的最后一刻：{x.get("end") or "（没写）"}
{("已经离开、最后不该在画面里的：" + "、".join(gone)) if gone else ""}
只有这几种算矛盾：动作里离开画面的人，尾图里还在；动作里没离开的人，尾图里不见了；动作里要走动或换姿势的人，两张图里位置和姿势几乎一样（他会定在原地）；关键东西最后的状态和剧本相反（该打开的还关着、该拿走的还在）。
表情、角度、小幅位置、画得好不好，都不算。拿不准就不算。'''}, {'type': 'text', 'text': '【首图】'}, img(a), {'type': 'text', 'text': '【尾图】'}, img(b),
                    {'type': 'text', 'text': '只输出 JSON：{"conflict": "一句话写明谁或什么、哪里矛盾；没有矛盾就给空字符串"}'}], max_tokens=800, step='看图·首尾核对'))
                why = str(d.get('conflict') or '').strip()[:120]
            except Exception as e:
                self.log('首尾图核对没做成，照旧用', job['id'], s['i'] + 1, str(e)[:120]); return
            if why:
                s.update(last=None, end_dropped=why)
            else:
                s['end_ok'] = True
        with ThreadPoolExecutor(PARALLEL) as ex:
            list(ex.map(one, todo))
        off = [s for s in todo if s.get('end_dropped') and s.get('last') is None]
        if off:
            t['warn'] = '；'.join(x for x in [t.get('warn'), *(f'第 {s["i"] + 1} 镜的结束画面和剧本对不上（{s["end_dropped"]}），这次没用它，改用文字描述' for s in off)] if x)
            self.log('结束画面和剧本对不上，没用', job['id'], [s['i'] + 1 for s in off])

    @staticmethod
    def _window(cues, i):
        v = cues[i]['voice'] if i < len(cues) else []
        return f'Speaking window: {v[0]["at"]:.1f}-{max(x["at"] + x["dur"] for x in v):.1f} s.' if v else 'Speaking window: none, mouths stay closed or react without words.'

    @staticmethod
    def _direct_rules(tool, top, ambient):
        """写动作提示词的规则，按模型分：一段话（Muse / Veo）或少量块标题（可灵 / Seedance）。不收尾帧的模型不提结束画面。
        2026-12-22 起不再要秒级时间表：5 秒镜头写成 0.3 秒一格、2100 字，成片大段定格。改成一个主动作 + 一个反应。"""
        ends = skillbook.ends_locked(tool); para = skillbook.fmt(tool) == 'paragraph'
        close = ('end on a clear, readable pose; when a LAST FRAME image is shown, the action lands exactly on it' if ends else
                 'end with ONE sentence on the pose after the main action: a clear, readable pose')
        if para:
            form = ('- FORMAT: ONE plain English paragraph, free of headings and blocks, in this order: the first-frame image sets the characters, their faces, clothes, '
                    'the room and the drawing style, and who stands where (described by looks); the action; the camera; light and drawing style in one sentence'
                    + (', plus the natural sounds of the action' if ambient else '') + '; the closing pose.')
        else:
            form = ('- Short blocks with these headings on their own lines: FIRST FRAME, ACTION, CAMERA, STYLE LOCK' + (', SOUND' if ambient else '') + '. '
                    'FIRST FRAME says the first-frame image defines the characters, their faces, clothes, the room and the drawing style, then who stands where.')
        return f'''Rules for every prompt:
- English, plain sentences, at most {top} characters, positive phrasing (say what is there and what happens; leave out phrasing like "does not" or "never").
{form}
- Name people by their looks (for example "the girl with round glasses and long hair"), since the model does not know names.
- ACTION: ONE main action and one reaction, in order, joined with "then" / "as"; beats in order, free of seconds and timestamps. The mover is already moving in the first frame (weight shifted, hand on the way), and anybody who walks, runs or leaves covers ground from the start, from where to where. {close[0].upper() + close[1:]}. Keep it physically simple, so that hands, paws and props stay consistent. State how many cookies, cups etc. there are when the image shows them.
- SAME CHARACTERS: describe only characters that are in the first frame, by where they are in it. If a character the action needs is small or far away in the image, say they walk closer from there. Never describe a character as if new.\n- OTHERS IN FRAME: the main character does the main action; everybody else keeps small natural movements (shifting weight, turning to look, a step closer, a reaction), so nobody stands frozen.
- EXITS: when somebody leaves the view, give the path and the way out (which door or frame edge), finish the exit early in the shot, and say the place they left stays empty afterwards.
- KEY PROPS: each has an approved design image below. Describe each key prop once, at the start of the prompt (shape, colour pattern, size compared with a hand), then call it by a short name ("the gem"), because the model may not see it in the first frame.
- PERFORMANCE: only what the camera sees: where each person looks, one change of expression, one body reaction. MOTIVE, GOAL and OBSTACLE stay out of the prompt. If the shot has a speaking window, the speaker's lips move while the line is said and rest closed afterwards; the others keep their mouths closed and listen. The dog behaves like a real dog with expressive ears, eyes and tail.
- CAMERA: one behaviour only, usually locked-off or a slow, steady dolly; shot size in words. A lens in mm is optional.
- THIS MODEL'S HABIT: {HABITS.get(tool, 'none known')}
- STYLE: the same drawing style, line quality, colours, faces, clothes and character count from start to end; a clean picture free of text.{chr(10) + '- SOUND: only quiet room tone and the natural sounds of the action (name them: steps, plate, paws, cloth). Voices and music are added later, so every character acts silently.' if ambient else ''}'''

    def direct(self, job, t, images, only=None):
        """把每镜的中文动作写成英文提示词（看着真正的首帧写），存进 prompt_en。only：只重写第几镜。"""
        p = job['params']; sb = p['storyboard']; tool = t['tool']; ambient = TOOLS[tool].get('ambient', False) and p.get('sound') == 'music'; cues = t.get('cues') or []
        todo = [s for s in t['segs'] if only is None or s['i'] == only]
        top = skillbook.anime_budget(tool) - 260; ends = skillbook.ends_locked(tool)
        ask = f'''Write one image-to-video prompt per shot for an animated family film ({LOOK[p["style_key"]]}). The target model receives ONLY the first-frame image shown for that shot plus your text. Every shot is cut straight to the next one.

Film idea (Chinese): {job["prompt"]}
Light and colour (Chinese): {sb["style"]}
Props (Chinese): {sb["props"]}

{self._direct_rules(tool, top, ambient)}

ANIMATION DIRECTION (follow it when choosing poses, order and wording):
{skillbook.sections(skillbook.ANIMATION, '3.', '4.', '5.', '6.', '7.')}

CAMERA CRAFT:
{skillbook.sections(skillbook.CINEMA, '2.', '3.')}

Look at each first frame carefully: when it differs from the Chinese description, start from what the image really shows.
Return JSON only: {{"prompts": {{{", ".join(f'"{s["i"]}": "..."' for s in todo)}}}}} with exactly {"this shot number" if len(todo) == 1 else "these shot numbers"}.'''
        content = [{'type': 'text', 'text': ask}]; pic = lambda b, e: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, e)).decode()}}
        for it in sb.get('items') or []:
            v = chosen(p['plates'].get(it['id']))
            content += [{'type': 'text', 'text': f'KEY PROP {it["name"]} (Chinese: {it["desc"]}), approved design:'}] + ([pic(Path(v['local']).read_bytes(), 512)] if v and Path(v['local']).is_file() else [])
        for s, x, b in zip(t['segs'], sb['shots'], images):
            if s not in todo:
                continue
            stay, gone = self._staying(x)
            content += [{'type': 'text', 'text': f'Shot {s["i"]}: {s["duration"]} seconds. Characters: {", ".join(x["who"]) or "none"}. Opening frame: {x["frame"]} Action: {x["action"]} Camera: {x["cam"]} Spoken line: {x["line"] or "none"}. ' + self._window(cues, s['i'])},
                        {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, 768)).decode()}}]
            if ends and isinstance(s.get('last'), int):
                content += [{'type': 'text', 'text': f'LAST FRAME of shot {s["i"]} (the model receives it too and must land on it): {x.get("end")}'}, {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(images[s['last']], 768)).decode()}}]
            elif x.get('end'):
                content += [{'type': 'text', 'text': f'Shot {s["i"]} should end like this (text only, one closing sentence on the pose after the main action): {x["end"]}'}]
            if gone:
                content += [{'type': 'text', 'text': f'By the end of shot {s["i"]} these have left the view and stay away: {", ".join(gone)}. Still visible: {", ".join(stay) or "nobody"}.'}]
        keys = [str(s['i']) for s in todo]; turn = content; best = None
        for k in range(2):
            got = self.planner._prompts(self.planner.chat(turn, max_tokens=16000, step='导演提示词·动画'), keys)
            bad = {i: [x for x in ([f'too long: {len(v)} characters, limit {top}'] if len(v) > top else []) + (['write it in English'] if len(re.findall(r'[\u4e00-\u9fff]', v)) > 4 else [])
                       + (['too short'] if len(v) < 120 else []) + skillbook.style_issues(v, tool)
                       + ([f'"{FROZEN.search(v[v.find("ACTION") + 1:]).group(0)}" freezes a person in mid-step: let them really travel, from where to where, or give a settled standing or sitting pose'] if FROZEN.search(v[v.find('ACTION') + 1:]) else [])] for i, v in got.items() if i in keys}
            bad = {i: x for i, x in bad.items() if x}
            if best is None or len(bad) < len(best[1]):
                best = (got, bad)
            if not bad:
                break
            turn = content + [{'type': 'text', 'text': 'Your previous answer:\n' + json.dumps({'prompts': got}, ensure_ascii=False) + '\n\nFix ONLY these problems and return the full JSON again:\n' + '\n'.join(f'- shot {i}: {"; ".join(x)}' for i, x in bad.items())}]
        got, bad = best
        hard = [i for i, v in got.items() if i in keys and (len(v) < 120 or len(v) > skillbook.REVISE_MAX.get(tool, 4000))]
        if hard:
            raise PlanError(f'第 {"、".join(str(int(i) + 1) for i in hard)} 镜的动作提示词不合格')
        for s in todo:
            s['prompt_en'] = got[str(s['i'])].rstrip() + ' ' + cast_line(sb['shots'][s['i']])

    def cleanup(self, status, days=30):
        """status(任务编号)->状态，不在自己队列里返回 None。30 天没动过、而且已经做完或删掉的动画，清掉分镜图。"""
        root = self.out / 'anime'
        for d in root.iterdir() if root.exists() else []:
            if d.is_dir() and time.time() - d.stat().st_mtime > days * 86400 and status(d.name) in ('deleted', 'done', 'needs_fix', 'failed', 'plan_failed'):
                shutil.rmtree(d, ignore_errors=True)

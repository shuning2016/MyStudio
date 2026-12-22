"""让 MyStudio 直接使用 skills/ 里的导演 skill（Higgsfield 系列）。

- 运行时读取 skills/<name>/SKILL.md（和需要的 references），不在代码里抄一份：skill 文件更新了，下次生成就用新的。
- 按这一单的内容挑 skill：写提示词总用 Seedance Prompt Writer；画面里有角色（真人、佛菩萨、卡通、动物都算）加 Acting Director；
  提到打斗加 Fight Scene（含动作词典）；提到怪物/生物加 Creature 的设计部分；有照片时加 Locations 里“参考图各管什么”那段。
- 这些 skill 原本写给“Claude 聊天 + Higgsfield 连接器”，和我们的管线有出入的地方，用 HOUSE_RULES 覆盖（放在 skill 之后，优先级更高）。
- lint() 按 skill 的硬规则检查写出来的提示词，有问题让模型改一次。
"""
import re
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parent / 'skills'

WRITER = 'higgsfield-seedance-prompt-writer'
ACTING = 'higgsfield-acting-director'      # higgsfield-acting-skill 是同一方法的旧版，不重复加载
LOCATIONS = 'higgsfield-locations'
FIGHT = 'higgsfield-fight-scene'
CREATURE = 'higgsfield-creature-sculpt-pipeline'
TRANSITIONS = 'mystudio-transitions'      # 我们自己写的：多段拼接时怎么接缝（2026-12-18，见 skill 里的来源）
CINEMA = 'mystudio-cinematography'        # 我们自己写的：景别、一个有理由的运动、焦段固定、构图层次（2026-12-19，所有视频都要电影级）
ANIMATION = 'mystudio-animation'          # 我们自己写的：动画导演（故事节拍、关键姿势、动作时间表、十二原理、声音），只给动画故事用（2026-12-19）
REVISION = 'mystudio-prompt-revision'     # 我们自己写的：按问题改提示词，先判断原因、再只换该换的句子（2026-12-18）

FIGHT_WORDS = r'打斗|打架|格斗|功夫|武打|对打|截拳道|咏春|李小龙|叶问|拳击|fight|brawl|combat|kung ?fu|jkd|wing ?chun'
CREATURE_WORDS = r'怪物|怪兽|妖怪|生物|外星|恐龙|巨龙|飞龙|精灵|仙子|人鱼|僵尸|monster|creature|alien|dragon|fairy|beast|undead'
PEOPLE_WORDS = r'我们|我和|家人|全家|孩子|女儿|儿子|爸|妈|爷|奶|姐|妹|哥|弟|他|她|人|people|family|kid|girl|boy|man|woman'

CHAR_WORDS = r'菩萨|佛|罗汉|观音|神仙|仙女|仙子|天使|神像|人物|人像|僧|卡通|动漫|玩偶|小猫|小狗|bodhisattva|buddha|figure|character|person|people|deity|angel|monk|cartoon'

# 每个模型一套写法（2026-12-22）：Muse / Veo 收一段自然英文就够，长的分块提示词它们执行不了（5 秒镜头写 2100 字、切到 0.3 秒一格，成片大段定格）。
# paragraph = 一段话；compact = 少量块标题的短提示词；blocks = Seedance 的完整块结构。
FORMAT = {'seedance': 'blocks', 'kling': 'compact', 'veo': 'paragraph', 'muse': 'paragraph', 'museapp': 'paragraph'}
BUDGET = {'kling': 1200, 'veo': 1000, 'seedance': 6000, 'muse': 1000, 'museapp': 1000}   # 字符上限：可灵接口约 2500 字，但短的更听话；Muse / Veo 一段 600–1000 字
ANIME_CAP = 2200   # 动画每镜的上限（只对 Seedance 起作用，其他模型的预算本来就更小）
MODEL_NOTE = {
    'seedance': 'Seedance 2.5 (dreamina-seedance-2-5). Use the block structure from the prompt-writer skill.',
    'kling': 'Kling V4. Short prompt: a few short headings (SCENE, CAMERA, ACTION, LIGHT AND STYLE), dense sentences, within the character budget.',
    'veo': 'Google Veo 3.1. One plain paragraph; Veo follows camera and lighting language well.',
    'muse': 'Meta Muse Video 2. One plain paragraph. It takes the first-frame image only, so describe how the shot ends in words. A segment that covers several images is ONE continuous take: travel through what those images show, in order, with one camera move from start to end. When the next segment opens on a different photo, that join is a plain cut between two pictures: keep the camera direction, speed and light consistent across it, and keep the new photo\'s own content intact.',
}
MODEL_NOTE['museapp'] = MODEL_NOTE['muse']   # 自己账号里的也是 Muse Video 2


def fmt(tool):
    return FORMAT.get(tool, 'compact')


def ends_locked(tool):
    """这个模型收不收尾帧：按 api/_core.py 的 TOOLS[tool]['last']，不写死名字。不认识的工具当作收。"""
    try:
        from _core import TOOLS, locks_end
    except ImportError:
        return True
    return locks_end(tool) if tool in TOOLS else True


def anime_budget(tool):
    return min(BUDGET.get(tool, 3000), ANIME_CAP)


def writer_core():
    """不是 Seedance 时只给 WRITER 里「只写看得见的、正面说法」几条：30 秒时间线、HARD CUT、v2v、拼接空镜、km/h、FOV 这些不给。"""
    w = load(WRITER)
    core = '\n\n'.join(x for x in section(w, 'CORE PRINCIPLE').split('\n\n') if not x.startswith('**Lean on'))
    rules = '\n'.join(x for x in section(w, 'PROMPTING RULES').splitlines() if not re.search(r'km/h|percent|meters|Atmosphere|human-height', x))
    return '\n\n'.join(x for x in (core, rules) if x)


def _strip_frontmatter(text):
    return re.sub(r'\A---\n.*?\n---\n', '', text, flags=re.S).strip()


def load(name, rel='SKILL.md'):
    f = SKILLS_DIR / name / rel
    return _strip_frontmatter(f.read_text(encoding='utf-8')) if f.exists() else ''


def available():
    return sorted(p.name for p in SKILLS_DIR.iterdir() if (p / 'SKILL.md').exists()) if SKILLS_DIR.exists() else []


def section(text, heading):
    """取 markdown 里某个 ## 标题下的内容（到下一个同级或更高标题为止）。"""
    m = re.search(rf'^(#+)\s*{re.escape(heading)}.*?$', text, re.M | re.I)
    if not m:
        return ''
    level = len(m.group(1))
    rest = text[m.end():]
    nxt = re.search(rf'^#{{1,{level}}}\s', rest, re.M)
    return (m.group(0) + rest[:nxt.start() if nxt else len(rest)]).strip()


def sections(name, *heads):
    """按标题开头取几节，例如 sections(ANIMATION, '3.', '4.')。"""
    t = load(name)
    return '\n\n'.join(x for x in (section(t, h) for h in heads) if x)


def has_characters(photos):
    """画面里有没有要“表演”的角色。和 people 不是一回事：people 只算真人（决定用哪家模型），画里的菩萨不是真人但照样要表演。
    旧分镜没有 characters 这一项，就从看图写的描述里认。"""
    return any(p.get('people') or (p['characters'] if 'characters' in p else
                                   re.search(CHAR_WORDS, f'{p.get("caption", "")} {p.get("composition", "")}', re.I)) for p in photos or [])


def pick(idea, photos, n_img, chained=False, tool=None):
    """这一单要用哪些 skill：返回 [(名字, 原因)]。chained：有两段以上要拼接。
    tool：写给哪个模型。名单不变，但 skill_text 按模型只取需要的部分（WRITER 全文只给 Seedance）。"""
    idea = idea or ''
    people = has_characters(photos) or (not n_img and re.search(PEOPLE_WORDS + '|' + CHAR_WORDS, idea, re.I))
    out = [(WRITER, '提示词写法（Seedance 用全文，其他模型只取「只写看得见的、正面说法」几条）' if tool and tool != 'seedance' else '提示词写法（所有工具）'), (CINEMA, '电影摄影：景别、镜头运动、焦段、构图')]
    if people:
        out.append((ACTING, '画面里有角色：给每个角色表演任务，眼神不发直'))
    if n_img:
        out.append((LOCATIONS, '照片作首尾帧：写清每张图管什么'))
    if chained:
        out.append((TRANSITIONS, '分段拼接：按转场 skill 设计接缝，镜头不在段尾停住'))
    if re.search(FIGHT_WORDS, idea, re.I):
        out.append((FIGHT, '提到打斗：用动作编排和动作词典'))
    if re.search(CREATURE_WORDS, idea, re.I):
        out.append((CREATURE, '提到怪物/生物：用造型设计部分'))
    return [(n, why) for n, why in out if (SKILLS_DIR / n / 'SKILL.md').exists()]


def skill_text(name, n_img, idea='', tool=None):
    """某个 skill 交给模型的内容：只放跟“写视频提示词”有关的部分。tool 为空 = 不按模型裁剪（分镜页显示用）。"""
    if name == WRITER and tool and tool != 'seedance':
        return writer_core()
    if name == TRANSITIONS and tool and not ends_locked(tool):   # 不收尾帧的模型没有 HANDOFF 可接：只给「什么时候切」
        return section(load(name), 'Cutting between photos')
    if name == LOCATIONS and n_img:
        return section(load(name), 'Using the location in a video')
    if name == CREATURE:
        t = load(name)
        return '\n\n'.join(x for x in (section(t, '2. Design the character'), section(t, 'Then make it move')) if x)
    if name == FIGHT:
        parts = [load(name), load(name, 'references/moves-catalog.md'), load(name, 'references/choreography-patterns.md')]
        if re.search('咏春|叶问|wing ?chun|ip ?man', idea, re.I):   # 默认是截拳道，提到咏春要换成咏春的动作
            parts.append(load(name, 'references/styles/wing-chun.md'))
        return '\n\n'.join(x for x in parts if x)
    return load(name)


def bundle(picked, n_img, idea='', tool=None):
    return '\n\n'.join(f'<skill name="{n}">\n{skill_text(n, n_img, idea, tool)}\n</skill>' for n, _ in picked)


def beat_guide():
    """写中文分镜时用的要点：直接取 skill 原文里的相关段落。"""
    w, a = load(WRITER), load(ACTING)
    t = load(TRANSITIONS); c = load(CINEMA)
    parts = [section(w, 'CORE PRINCIPLE'), section(w, 'DIRECTING'), section(w, 'PROMPTING RULES'), section(a, 'Core principle'),
             section(t, 'Core principle'), section(t, 'Choosing the transition'), section(t, 'Storyboard (Chinese beats)'),
             section(c, '1. Shot sizes tell the story'), section(c, '2. One motivated move per shot')]
    return '\n\n'.join(x for x in parts if x)


REVISE_RATIO = 1.1   # 按问题改提示词：新的最多比旧的长 10%（或到这个模型的预算），允许删掉失效的句子；以前是 +800 字，每重做一次提示词就更长
REVISE_SLACK = 300   # 整段重写（compile 带 revise）时最多多给的字数；预算小的模型只给 10%，见 revise_slack()


def revise_slack(tool):
    return min(REVISE_SLACK, BUDGET.get(tool, 3000) // 10)


def revise_limit(tool, old):
    """改旧提示词时新提示词的字数上限：max(这个模型的预算, 旧长度 × 1.1)。"""
    return max(BUDGET.get(tool, 3000), round(len(old or '') * REVISE_RATIO))


def house_rules(tool, sound, slack=0, chained=False):
    """管线自己的规则（放在 skill 之后，优先级更高）。按模型分：一段话 / 短块 / Seedance 块结构；不收尾帧的模型不提尾帧。
    这里的文字会被模型照抄进提示词，所以自己也只用正面说法。"""
    f, ends, top = fmt(tool), ends_locked(tool), BUDGET.get(tool, 3000) + slack
    close = 'the closing sentence names the composition the shot reaches' if ends else 'one closing sentence with the pose after the main action'
    if ends:
        refs = ('The photos are passed through the API as the FIRST-FRAME image and, when present, the LAST-FRAME image. Say in a short phrase what each one defines, '
                'e.g. "First-frame image = the opening frame: the people, their faces, clothes and the place. Last-frame image = the closing frame the shot reaches."')
    else:
        refs = ('ONE photo is passed through the API, as the FIRST-FRAME image. Say in a short phrase what it defines, e.g. "The first-frame image sets the people, '
                'their faces, clothes and the place." This model receives the opening picture only: describe how the shot ends in words, with one sentence on the pose after the main action.')
    seam = ''
    if chained and ends and f != 'paragraph':
        seam = ('\n- The segments are joined into ONE film, so the seams must be invisible (see the mystudio-transitions skill). A segment that follows another may open with a short '
                'HANDOFF IN block, and one that is followed by another may end with a short HANDOFF OUT block: the pair describes the same camera move, direction and speed word, '
                'the same subject action in progress and the same light. A segment that has a next one keeps moving through its final moment: it reaches the last-frame '
                'composition while still moving. Use the planned seam type for each join.')
    elif chained and ends:
        seam = ('\n- The segments are joined into ONE film. A segment that follows another opens with the camera move and the action already in progress; one that is followed '
                'by another ends on a sentence where the camera and the subject are still moving as they reach the last-frame composition. Keep the same move, direction, '
                'speed word and light across each join.')
    elif chained:
        seam = ('\n- The segments are joined into ONE film. A segment that opens on a photo follows a plain cut; a segment that opens on the closing picture of the previous one '
                'continues the same take, with its camera move and action already in progress. Keep the camera direction, speed word and light consistent across each join, '
                'and end every segment on the pose after the main action while the camera move gently continues.')
    if f == 'paragraph':
        form = (f'- FORMAT: ONE plain English paragraph of about 600–{top} characters, free of headings and blocks. In this order: who is in frame and where (one sentence, '
                'people described by their looks); ONE main action plus at most one reaction, in order, joined with "then" / "as"; the camera (shot size plus one move '
                f'or locked-off, with words like slow, steady, gentle); light and style in one sentence; {close}.')
    elif f == 'compact':
        form = ('- FORMAT: a few short headings (SCENE, CAMERA, ACTION, LIGHT AND STYLE) with dense sentences. ACTION holds ONE main action plus at most one reaction, '
                f'in order, joined with "then" / "as"; {close}.')
    else:
        form = ('- FORMAT: the block structure of the prompt-writer skill. ACTION holds 2–3 beats in order, joined with "then" / "as": one main action, the rest are reactions. '
                'These segments are short, so the 30-SECOND TIMELINES (timed stages), HARD CUT and v2v sections of that skill are out of scope here.')
    if sound == 'native':
        audio = 'Native audio is generated: ' + ('one short sentence on ambient sound only is allowed.' if f == 'paragraph' else 'an AUDIO block with ambient sound only is allowed.')
    else:
        audio = 'The video is generated silent and music is added afterwards: ' + ('leave sound out of the prompt.' if f == 'paragraph' else 'omit the AUDIO block.')
    lines = [
        'HOUSE RULES FOR THIS PIPELINE (these override the skills above where they differ):',
        f'- Target model: {MODEL_NOTE.get(tool, tool)} Each prompt must stay within {top} characters.',
        form,
        '- Order of beats, not a clock: write the action as beats joined with then / as / while, and leave out timestamps and per-second charts. '
        'Whoever moves is already moving in the first moment.',
        f'- There is no Higgsfield connector and no Elements, so @tags are unavailable. {refs}',
        '- Each segment is generated separately and then stitched. Treat every segment as one continuous shot from its first moment to its last. '
        'Describe only what happens inside this segment, with no story summary of the others.' + seam,
        '- These are real family photos: keep every person exactly as in the images, only the people the images show, only events the idea and photos support.',
        f'- {audio}',
    ]
    if f != 'paragraph':
        lines.append('- Resolution, aspect ratio and duration are set by the system: skip OUTPUT SETTINGS.')
    lines += [
        '- Cinematography (mystudio-cinematography skill): name the shot size and ONE camera behaviour (locked-off, slow dolly in or out, steady lateral track, '
        'slow pan or tilt, gentle crane) with its direction, described with plain speed words (slow, steady, gentle, brisk). Move the camera physically (dolly) '
        'instead of zooming; a lens in mm is optional. Horizon on a third, subject on a third with lead room, a foreground layer when the photo has one, '
        'every key subject whole in frame throughout.',
        '- Acting (this overrides the acting skills): write only what the camera sees: where each person looks, one change of expression, one body reaction. '
        'MOTIVE, GOAL and OBSTACLE are for your own thinking; they stay out of the prompt.',
        '- English, positive phrasing: describe what is there and what holds (e.g. "stays upright, feet planted"). Plain words for speed and light '
        '(slow, steady; warm late-afternoon sun from the left) instead of numbers such as speeds, colour temperatures, percentages or FOV degrees.',
        '- Output JSON only, no code fences: {"prompts": {"<segment key>": "<prompt text>"}}',
    ]
    return '\n'.join(lines)


# 只拦「does not / doesn't / never + 动词」这类句式：模型会照着否定句把那件事画出来。普通的 no / without 不算（误报太多，逼着改好句子）。
NEG = re.compile(r"\b(?:(?:do|does|did|is|are|was|were|will|would|can|could|should|must)\s+not|don't|doesn't|didn't|isn't|aren't|wasn't|weren't|won't|can't|cannot|"
                 r"couldn't|shouldn't|mustn't|never)\s+[a-z]+", re.I)
CHART = re.compile(r'\d+(?:\.\d+)?\s*(?:s|sec)?\s*(?:[–-]|to)\s*\d+(?:\.\d+)?\s*(?:s\b|sec)', re.I)   # 「0.0–0.6 s」「2-4s」这种秒级时间段
HEADING = re.compile(r'^[A-Z][A-Z /&—–-]{3,}(?::|\s*$)', re.M)
END_WORDS = re.compile(r'last[- ]frame|END STATE|HANDOFF', re.I)


def style_issues(prompt, tool):
    """按模型的写法查：秒级时间表、不收尾帧却写了尾帧、一段话的模型写成了分块。lint 和动画提示词共用。"""
    out = []
    if len(CHART.findall(prompt or '')) >= 2:
        out.append('write the action as beats in order joined with then / as, without a per-second timing chart')
    if not ends_locked(tool) and END_WORDS.search(prompt or ''):
        out.append('this model takes the first-frame image only: drop the last-frame / END STATE / HANDOFF wording and end with one sentence on the pose after the main action')
    if fmt(tool) == 'paragraph' and HEADING.search(prompt or ''):
        out.append('write one paragraph without block headings')
    return out


STOP = re.compile(r"\b(settl\w*|comes? to (a )?(rest|stop|halt)|slows? (down )?to (a )?(stop|halt|standstill)|holds? (still|steady|on)|freez\w*|paus\w*|stops?|stands? still|motionless|static)\b", re.I)


def block(prompt, name):
    """取提示词里某个大写标题块的正文（到下一个大写标题为止）。"""
    m = re.search(rf'^{name}\b.*?$(.*?)(?=^[A-Z][A-Z /&—–-]{{3,}}$|\Z)', prompt or '', re.M | re.S)
    return m.group(1).strip() if m else ''


REVISE_MAX = {'kling': 2490, 'veo': 4300, 'seedance': 6800, 'muse': 6800, 'museapp': 6800}   # 接口能收的硬上限（动画提示词超过它就不交）；改写的字数上限见 revise_limit()
CAUSES = ('prompt', 'too_much', 'image', 'not_real')


def apply_edits(prompt, edits):
    """把「原句 → 新句」逐条换进旧提示词。返回 (新提示词, 问题列表)；没被点名的句子由程序保证一字不动。"""
    bad = []
    for i, e in enumerate(edits, 1):
        n = prompt.count(e['find']) if e['find'] else 0
        if n != 1:
            bad.append(f'edit {i} (issue {e["issue"]}): "find" occurs {n} times in the prompt, it must match exactly once: {e["find"][:80]!r}')
        elif e['find'] == e['replace']:
            bad.append(f'edit {i} (issue {e["issue"]}): "replace" is identical to "find"')
        else:
            prompt = prompt.replace(e['find'], e['replace'])
    return prompt, bad


def check_revision(old, d, issues, seg, tool):
    """查一份改写：每条问题都判断了原因、该改的都有对应的改动、没借机改别的。返回 (新提示词, triage, edits, 问题列表)。"""
    bad = []; by = {}
    for x in d.get('triage') or []:
        if isinstance(x, dict) and str(x.get('issue')).isdigit():
            by[int(x['issue'])] = x
    edits = [dict(issue=int(e['issue']), find=str(e.get('find') or ''), replace=str(e.get('replace') or ''), zh=str(e.get('zh') or '').strip()[:200])
             for e in d.get('edits') or [] if isinstance(e, dict) and str(e.get('issue')).isdigit()]
    for n, it in enumerate(issues, 1):
        x = by.get(n) or {}; mine = [e for e in edits if e['issue'] == n]
        if x.get('cause') not in CAUSES:
            bad.append(f'issue {n}: missing from triage or cause is not one of {"/".join(CAUSES)}'); continue
        if it.get('who') == 'user' and x['cause'] == 'not_real':
            bad.append(f'issue {n} was written by the user who watched the film: it is real, find its cause')
        if x['cause'] in ('prompt', 'too_much') and not mine:
            bad.append(f'issue {n}: cause is {x["cause"]} but no edit fixes it')
        if x['cause'] == 'not_real' and mine:
            bad.append(f'issue {n}: judged not_real, so leave the prompt alone (or change the cause)')
        if not str(x.get('why') or '').strip():
            bad.append(f'issue {n}: "why" must cite the seconds or photo you relied on')
        if x['cause'] == 'image' and not str(x.get('todo') or '').strip():
            bad.append(f'issue {n}: "todo" must say what to change in the picture, aspect ratio or length')
    for e in edits:
        if not 1 <= e['issue'] <= len(issues):
            bad.append(f'an edit points to issue {e["issue"]}, which does not exist')
        elif not e['zh']:
            bad.append(f'edit for issue {e["issue"]}: "zh" is empty')
    new, b2 = apply_edits(old, edits); bad += b2
    top = revise_limit(tool, old)
    if len(new) > top:
        bad.append(f'the patched prompt is {len(new)} characters, limit {top}: shorten inside the passages you replace, or delete sentences that did not work')
    had = set(lint(old, seg, tool, 10 ** 6))      # 旧提示词本来就有的小毛病不算，免得逼它去改没问题的句子
    bad += [x for x in lint(new, seg, tool, 10 ** 6) if x not in had]
    triage = [dict(n=n, who=it.get('who', 'ai'), at=it.get('at'), desc=it.get('desc', ''), cause=(by.get(n) or {}).get('cause'),
                   why=str((by.get(n) or {}).get('why') or '')[:300], todo=str((by.get(n) or {}).get('todo') or '')[:300],
                   edits=[dict(old=e['find'], new=e['replace'], zh=e['zh']) for e in edits if e['issue'] == n]) for n, it in enumerate(issues, 1)]
    return new, triage, edits, bad


def lint(prompt, seg, tool, slack=0):
    """按硬规则查一条提示词，返回问题列表（空 = 通过）。只查模型真的执行得了的东西：
    不再逼写 mm、FOV 锚点、km/h、Kelvin、HANDOFF 块（2026-12-22：模型执行不了，反而挤掉正事）。"""
    issues = []
    if not prompt or len(prompt) < 80:
        return ['prompt is empty or too short']
    cjk = len(re.findall(r'[\u4e00-\u9fff]', prompt))
    if cjk > len(prompt) * 0.02:
        issues.append('write it in English (it contains Chinese text)')
    top = BUDGET.get(tool, 3000) + slack
    if len(prompt) > top:
        issues.append(f'too long: {len(prompt)} characters, limit {top}')
    negs = sorted({m.group(0).lower() for m in NEG.finditer(prompt)})
    if negs:
        issues.append('rewrite negative phrasing positively, say what happens instead (found: ' + ', '.join(negs) + ')')
    if re.search(r'\bzoom(s|ed|ing)?\b', prompt, re.I):
        issues.append('replace the zoom with a physical camera move (dolly in/out) and keep the focal length fixed')
    if '@' in prompt:
        issues.append('remove @tags; refer to the first-frame / last-frame image instead' if ends_locked(tool) else 'remove @tags; refer to the first-frame image instead')
    secs = [float(x) for x in re.findall(r'(\d+(?:\.\d+)?)\s*(?:s\b|sec|seconds?)', prompt)]
    if secs and max(secs) > seg['duration'] + 0.01:
        issues.append(f'times go past this segment\'s {seg["duration"]} seconds')
    issues += style_issues(prompt, tool)
    if isinstance(seg.get('first'), int) and not re.search(r'first[- ]frame', prompt, re.I):
        issues.append('say what the first-frame image defines')
    if ends_locked(tool) and seg.get('last') is not None and not re.search(r'last[- ]frame', prompt, re.I):
        issues.append('say what the last-frame image defines and land the ending on it')
    if seg.get('has_next'):   # HANDOFF OUT 不再强制；写了的话，里面别停住
        out = block(prompt, 'HANDOFF OUT')
        if out and STOP.search(out):
            issues.append('in HANDOFF OUT keep the motion alive through the final second; reach the composition while still moving (found: ' + ', '.join(sorted({m.group(0).lower() for m in STOP.finditer(out)})) + ')')
    return issues

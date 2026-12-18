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

FIGHT_WORDS = r'打斗|打架|格斗|功夫|武打|对打|截拳道|咏春|李小龙|叶问|拳击|fight|brawl|combat|kung ?fu|jkd|wing ?chun'
CREATURE_WORDS = r'怪物|怪兽|妖怪|生物|外星|恐龙|巨龙|飞龙|精灵|仙子|人鱼|僵尸|monster|creature|alien|dragon|fairy|beast|undead'
PEOPLE_WORDS = r'我们|我和|家人|全家|孩子|女儿|儿子|爸|妈|爷|奶|姐|妹|哥|弟|他|她|人|people|family|kid|girl|boy|man|woman'

CHAR_WORDS = r'菩萨|佛|罗汉|观音|神仙|仙女|仙子|天使|神像|人物|人像|僧|卡通|动漫|玩偶|小猫|小狗|bodhisattva|buddha|figure|character|person|people|deity|angel|monk|cartoon'

FOV_STEPS = {180, 107, 84, 63, 47, 29, 18, 12, 8}
BUDGET = {'kling': 2200, 'veo': 3500, 'seedance': 6000}   # 字符上限（可灵接口约 2500 字；Veo/Seedance 留余量），待实测校准
MODEL_NOTE = {
    'seedance': 'Seedance 2.5 (dreamina-seedance-2-5). Use the full block structure from the prompt-writer skill.',
    'kling': 'Kling V4. Its prompt field is short: keep only the blocks that matter (SCENE CONTEXT, ACTIVE REFERENCES, FIRST FRAME, CAMERA, ACTION with END STATE, PERFORMANCE if people, LIGHTING, POSITIVE LOCKS, plus HANDOFF IN / HANDOFF OUT when the segment is chained), dense sentences, within the character budget.',
    'veo': 'Google Veo 3.1. Use the block structure, compact; Veo follows camera and lighting language well.',
}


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


def has_characters(photos):
    """画面里有没有要“表演”的角色。和 people 不是一回事：people 只算真人（决定用哪家模型），画里的菩萨不是真人但照样要表演。
    旧分镜没有 characters 这一项，就从看图写的描述里认。"""
    return any(p.get('people') or (p['characters'] if 'characters' in p else
                                   re.search(CHAR_WORDS, f'{p.get("caption", "")} {p.get("composition", "")}', re.I)) for p in photos or [])


def pick(idea, photos, n_img, chained=False):
    """这一单要用哪些 skill：返回 [(名字, 原因)]。chained：有两段以上要拼接。"""
    idea = idea or ''
    people = has_characters(photos) or (not n_img and re.search(PEOPLE_WORDS + '|' + CHAR_WORDS, idea, re.I))
    out = [(WRITER, '提示词写法（所有工具）')]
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


def skill_text(name, n_img, idea=''):
    """某个 skill 交给模型的内容：只放跟“写视频提示词”有关的部分。"""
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


def bundle(picked, n_img, idea=''):
    return '\n\n'.join(f'<skill name="{n}">\n{skill_text(n, n_img, idea)}\n</skill>' for n, _ in picked)


def beat_guide():
    """写中文分镜时用的要点：直接取 skill 原文里的相关段落。"""
    w, a = load(WRITER), load(ACTING)
    t = load(TRANSITIONS)
    parts = [section(w, 'CORE PRINCIPLE'), section(w, 'DIRECTING'), section(w, 'PROMPTING RULES'), section(a, 'Core principle'),
             section(t, 'Core principle'), section(t, 'Choosing the transition'), section(t, 'Storyboard (Chinese beats)')]
    return '\n\n'.join(x for x in parts if x)


REVISE_SLACK = 800   # 修改旧提示词时多给一点字数：否则为了塞进上限会顺手压缩没问题的句子，用户看不出真正改了哪里


def house_rules(tool, sound, slack=0, chained=False):
    seam = ('''
- The segments are joined into ONE film, so the seams must be invisible (see the mystudio-transitions skill). Every segment that follows another starts with a HANDOFF IN block; every segment that is followed by another ends with a HANDOFF OUT block. '''
            '''A HANDOFF OUT and the next HANDOFF IN describe the same camera move, direction and km/h speed and the same subject action in progress, and repeat the same Kelvin and light direction. '''
            '''A segment that has a next one keeps moving through its final second: it reaches the last-frame composition while still moving, it never settles or comes to rest. '''
            '''Use the planned seam type for each join.''') if chained else ''
    return f'''HOUSE RULES FOR THIS PIPELINE (these override the skills above where they differ):
- Target model: {MODEL_NOTE.get(tool, tool)} Each prompt must stay within {BUDGET.get(tool, 3000) + slack} characters.
- There is no Higgsfield connector and no Elements: never write @tags. The photos are passed through the API as the FIRST-FRAME image and, when present, the LAST-FRAME image. In ACTIVE REFERENCES say what each one defines, e.g. "First-frame image = the opening frame: the people, their faces, clothes and the place. Last-frame image = the closing frame the shot must land on."
- Each segment is generated separately and then stitched. Treat every segment as one continuous shot; the camera does not cut on its own. Describe only what happens inside this segment, no story summary of the others.{seam}
- If you mention seconds, stay inside this segment's own duration; never state a longer total length.
- These are real family photos: keep every person exactly as in the images, add no people, invent no events that the idea and photos do not support.
- {"The video is generated silent and music is added afterwards: omit the AUDIO block." if sound != "native" else "Native audio is generated: an AUDIO block with ambient sound only is allowed."}
- Resolution, aspect ratio and duration are set by the system: skip OUTPUT SETTINGS.
- English, positive phrasing only, FOV only from the anchor table, white balance in Kelvin, speeds in km/h.
- Output JSON only, no code fences: {{"prompts": {{"<segment key>": "<prompt text>"}}}}'''


NEG = re.compile(r"\b(no|not|don't|doesn't|never|without|avoid|isn't|aren't|nothing)\b", re.I)


STOP = re.compile(r"\b(settl\w*|comes? to (a )?(rest|stop|halt)|slows? (down )?to (a )?(stop|halt|standstill)|holds? (still|steady|on)|freez\w*|paus\w*|stops?|stands? still|motionless|static)\b", re.I)


def block(prompt, name):
    """取提示词里某个大写标题块的正文（到下一个大写标题为止）。"""
    m = re.search(rf'^{name}\b.*?$(.*?)(?=^[A-Z][A-Z /&—–-]{{3,}}$|\Z)', prompt or '', re.M | re.S)
    return m.group(1).strip() if m else ''


def lint(prompt, seg, tool, slack=0):
    """按 skill 的硬规则查一条提示词，返回问题列表（空 = 通过）。"""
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
        issues.append('rewrite negative phrasing positively (found: ' + ', '.join(negs) + ')')
    bad = sorted({int(x) for x in re.findall(r'(\d+)\s*°', prompt)} - FOV_STEPS)
    if bad:
        issues.append('FOV must be one of 180/107/84/63/47/29/18/12/8 degrees (found: ' + ', '.join(map(str, bad)) + ')')
    if '@' in prompt:
        issues.append('remove @tags; refer to the first-frame / last-frame image instead')
    secs = [float(x) for x in re.findall(r'(\d+(?:\.\d+)?)\s*(?:s\b|sec|seconds?)', prompt)]
    if secs and max(secs) > seg['duration'] + 0.01:
        issues.append(f'times go past this segment\'s {seg["duration"]} seconds')
    if isinstance(seg.get('first'), int) and not re.search(r'first[- ]frame', prompt, re.I):
        issues.append('say what the first-frame image defines')
    if seg.get('last') is not None and not re.search(r'last[- ]frame', prompt, re.I):
        issues.append('say what the last-frame image defines and land the END STATE on it')
    if seg.get('has_prev') and not re.search(r'^HANDOFF IN\b', prompt, re.M):
        issues.append('add a HANDOFF IN block: this segment starts with the previous segment\'s camera move and action already in progress, same direction and km/h')
    if seg.get('has_next'):
        out = block(prompt, 'HANDOFF OUT')
        if not out:
            issues.append('add a HANDOFF OUT block: through the final second the camera move and action continue at the same speed into the next segment')
        elif STOP.search(out):
            issues.append('in HANDOFF OUT keep the motion alive through the final second; reach the composition while still moving (found: ' + ', '.join(sorted({m.group(0).lower() for m in STOP.finditer(out)})) + ')')
    return issues

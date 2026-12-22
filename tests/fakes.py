"""测试用的假 Compass（对话 / 配乐 / 视频），storyboard_test 和 ui_flow_test 共用。"""
import base64, json, re, subprocess, tempfile
from pathlib import Path
import os, sys
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'api')]
from pipeline import ffmpeg_bin  # noqa: E402


def wav(seconds=3):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'm.wav'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'sine=frequency=330:duration={seconds}', str(f)], check=True)
        return f.read_bytes()


class Resp:
    def __init__(self, code, obj):
        self.status_code = code; self._o = obj; self.text = json.dumps(obj, ensure_ascii=False)
    def json(self):
        return self._o


class FakeCompassAI:
    """假的对话 + 配乐接口。people=照片里是否有人；music_ok=配乐是否成功；balance=False 模拟余额不足。"""
    def __init__(self, people=True, music_ok=True, balance=True, direct='ok', down=()):
        """direct：导演提示词这一步的表现。ok=一次合格；fix=第一次不合格、改一次后合格；fail=返回坏格式。"""
        self.people, self.music_ok, self.balance, self.direct = people, music_ok, balance, direct
        self.revise = None; self.where = None   # revise(旧提示词, 几条问题, 请求全文)→回复；where：每张照片的 heads / main
        self.calls = []; self.texts = []; self.bodies = []; self.down = set(down)   # down：模拟下线/出错的模型
    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(url)
        if 'claude' in str((json or {}).get('model')):   # Claude 只许走个人密钥直连官方，绝不经过 Compass
            assert url == 'https://api.anthropic.com/v1/messages' and headers.get('x-api-key') == 'personal' and 'Authorization' not in headers, url
            if not self.balance:
                return Resp(400, {'error': {'message': 'Your credit balance is too low to access the Anthropic API.'}})
        else:
            assert 'x-api-key' not in headers, '个人密钥不能发给 Compass'
        if not self.balance:
            return Resp(402, {'retcode': 40200, 'message': 'Team: X, balance not enough.'})
        if url.endswith('/chat/completions') or url.endswith('/messages'):
            anth = url.endswith('/messages')
            if anth and 'claude' not in json.get('model', ''):
                return Resp(404, {'retcode': 40403})
            if not anth and 'claude' in json.get('model', ''):
                return Resp(404, {'retcode': 40403, 'message': 'Model not supported by this endpoint'})   # 和真 Compass 一样
            self.bodies.append(json)
            if json.get('model') in self.down:
                return Resp(503, {'message': 'model unavailable'})
            text = '\n\n'.join(c['text'] for c in json['messages'][0]['content'] if c['type'] == 'text')
            n = sum(1 for c in json['messages'][0]['content'] if c['type'] in ('image_url', 'image'))
            self.texts.append(text)
            if 'Segments to write' in text:
                if self.direct == 'fail':
                    return Resp(200, {'content': [{'type': 'text', 'text': '抱歉，写不出来'}], 'stop_reason': 'end_turn'})
                bad = self.direct == 'fix' and 'Fix ONLY these problems' not in text
                out = {'prompts': {}}
                for k, dur, last, rest in re.findall(r'- key "(\S+)": (\d+) seconds\..*?(?:Last frame = |Ending = )(image \d+|none|)(.*)', text):
                    body = ('SCENE CONTEXT\nA family walks along a river path at golden hour.\n\nACTIVE REFERENCES\n'
                            'First-frame image = the opening frame: the people, faces, clothes and place, 100% matching the reference.'
                            + (' Last-frame image = the closing frame the shot lands on.' if last not in ('none', '') else '') +
                            '\n\nCAMERA\nEye-level 47° tracking shot moving at 3 km/h beside them; the lens stays at 50 mm for the whole shot.\n\nACTION\nThey walk forward together; '
                            f'END STATE at {dur}s: the frame holds the closing composition.\n\nLIGHTING\nLow sun from camera left, 4000K.\n\n'
                            'POSITIVE LOCKS\nSame three people, same clothes, clean frame throughout.'
                            + ('\n\nHANDOFF IN\nPicks up exactly where the previous segment left off: tracking at 3 km/h already in progress.' if 'Seam INTO' in rest else '')
                            + ('\n\nHANDOFF OUT\nThrough the final second: tracking at 3 km/h, still moving; light stays 4000K from camera left.' if 'Followed by another' in rest else ''))
                    if 'ONE plain English paragraph' in text:   # Muse / Veo 的写法：一段话，不分块
                        body = ('The first-frame image sets the family, their faces, clothes and the river path.' + (' The last-frame image is the closing picture.' if last not in ('none', '') else '') +
                                ' The three of them walk forward together, then the girl points at the water as her father turns to look. Medium shot, a slow, steady track beside them. '
                                'Warm low sun from the left, soft film look. They end side by side, looking at the river.')
                    out['prompts'][k] = ('不要回头，do not look back. 50° ' + body) if bad else body
            elif '<old_prompt>' in text:      # 按问题改提示词：每条问题给一处补丁
                if self.direct == 'fail':
                    return Resp(200, {'content': [{'type': 'text', 'text': '抱歉，写不出来'}], 'stop_reason': 'end_turn'})
                old = text.split('<old_prompt>\n')[1].split('\n</old_prompt>')[0]
                n = len(re.findall(r'^\d+\. \[', text.split('Issues:\n')[1].split('\n\nPrompt that produced')[0], re.M))
                line = next(x for x in old.split('\n') if len(x) > 40)
                out = self.revise(old, n, text) if self.revise else {
                    'triage': [{'issue': i + 1, 'cause': 'prompt', 'why': f'第 1 秒能看到（{i + 1}）', 'todo': ''} for i in range(n)],
                    'edits': [{'issue': 1, 'find': line, 'replace': line + ' FIXED.', 'zh': '原来没写清 → 现在写明了'}] +
                             [{'issue': i + 1, 'find': ' FIXED.' if i == 1 else f' FIXED{i - 1}.', 'replace': (' FIXED.' if i == 1 else f' FIXED{i - 1}.') + f' FIXED{i}.', 'zh': '补上'} for i in range(1, n)]}
            elif 'heads' in text and '"title"' not in text:   # 只问人在哪
                out = {'photos': [dict(i=i + 1, **(self.where[i] if self.where else dict(heads=[], main=None))) for i in range(n)]}
            elif '"photos"' in text:
                out = {'photos': [{'i': i + 1, 'caption': f'照片{i + 1}的画面', 'people': self.people, **(self.where[i] if self.where else {})} for i in range(n)],
                       'title': '测试', 'style': '温暖胶片感，缓慢推镜', 'music_zh': '温暖钢琴', 'music': 'warm piano'}
            else:
                keys = re.findall(r'^- (\S+)：', text, re.M)
                out = {'beats': {k: f'AI 写的分镜 {k}' for k in keys}}
            reply = '好的：\n```json\n' + __import__('json').dumps(out, ensure_ascii=False) + '\n```'
            if anth:
                return Resp(200, {'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': reply}], 'stop_reason': 'end_turn',
                                  'usage': {'input_tokens': 10000, 'output_tokens': 2000}})
            return Resp(200, {'choices': [{'message': {'content': reply}}]})
        if ':generateContent' in url:
            if not self.music_ok:
                return Resp(500, {'error': 'x'})
            return Resp(200, {'candidates': [{'content': {'parts': [{'inlineData': {'mimeType': 'audio/wav',
                                                                                     'data': base64.b64encode(wav()).decode()}}]}}]})
        if ':predict' in url:
            return Resp(500, {'error': 'lyria-002 也不可用'})
        return Resp(404, {})


class FakeVideo:
    def __init__(self): self.calls = []
    def submit(self, base, token, task, prompt, ratio, images):
        self.calls.append(dict(tool=task['tool'], seg=task['seg'], audio=task['audio'], prompt=prompt, n_img=len(images)))
        return f'tid-{len(self.calls)}', None, task['ratio']
    def check(self, base, token, tool, tid):
        return {'status': 'done', 'video_url': f'https://cos.example.com/{tid}.mp4', 'usd': 0.5}



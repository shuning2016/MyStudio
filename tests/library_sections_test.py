"""素材库固定分区（2026-12-20）：角色 / 场景 / 成品（照片视频、动画）。
做动画可以直接选「场景」里的图（不花钱画），画好的场景能存回「场景」，成品默认进「成品」。离线测试。"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'api')]
import _library as lib
import _anime
from _mvqueue import LocalDB
from _owner import Owned
from maclib import MacLibrary
from pipeline import ffmpeg_bin

fails = []
def check(name, ok, info=''):
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else f'  {info}')); ok or fails.append(name)

def raises(fn, word=''):
    try:
        fn(); return False
    except (ValueError, LookupError) as e:
        return word in str(e)

def jpg(color='red'):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s=320x180', '-frames:v', '1', str(f)], check=True)
        return f.read_bytes()

db = LocalDB(':memory:'); me, you = Owned(db, 'u1'), Owned(db, 'u2')
tmp = Path(tempfile.mkdtemp())

# ---- 旧库：角色放在「卡通人物」，里面有子文件夹和文件 ----
old = lib.add_folder(me, '卡通人物')['id']; summer = lib.add_folder(me, '夏装', old)['id']; mine = lib.add_folder(me, '日本行')['id']
def asset(owner, name, folder, kind='image', status='ready'):
    aid = os.urandom(8).hex()
    owner.q('INSERT INTO MyVideoAsset (id, folder, kind, name, ext, status, created, updated) VALUES (?,?,?,?,?,?,?,?)', [aid, folder, kind, name, 'jpg', status, time.time(), time.time()])
    (tmp / f'{aid}.jpg').write_bytes(jpg('red' if '正面' in name else 'blue'))
    return aid
front = asset(me, '小明_C_正面', old); asset(me, '小明_C_校服', summer)
loose = asset(me, '海边的冰激凌时光', None, 'video')

d = lib.handle_get(me, {})
sys_of = {f['sys']: f for f in d['folders'] if f.get('sys')}
check('第一次打开自动补齐五个固定分区', sorted(sys_of) == sorted(['角色', '场景', '成品', '成品/照片视频', '成品/动画']), str(sys_of.keys()))
check('旧的「卡通人物」直接改名成「角色」，里面的东西原样不动', sys_of['角色']['id'] == old and any(f['id'] == summer and f['parent'] == old for f in d['folders']))
check('自己建的文件夹不是分区', not next(f for f in d['folders'] if f['id'] == mine).get('sys'))
lib.handle_get(me, {}); n = len(lib.folders(me))
check('再打开不会重复建', n == len(d['folders']), f'{n} vs {len(d["folders"])}')
check('每个人有自己的分区，互不影响', sorted(f['sys'] for f in lib.handle_get(you, {})['folders'] if f.get('sys')) == sorted(sys_of) and n == len(lib.folders(me)))
check('改名前的角色照样认得出来', '小明' in _anime.roster(me, 'C')['chars'])

# ---- 分区不能改名、移动、删除；里面的随便改 ----
check('分区不能改名', raises(lambda: lib.edit_folder(me, old, '人物'), '固定分区'))
check('分区不能移到别处', raises(lambda: lib.edit_folder(me, sys_of['成品/动画']['id'], None, mine), '固定分区'))
check('分区不能删', raises(lambda: lib.delete_folder(me, sys_of['场景']['id']), '固定分区'))
check('含分区的上级也不能删', raises(lambda: lib.delete_folder(me, sys_of['成品']['id']), '固定分区'))
check('保存分区时名字和位置没变：不报错', lib.edit_folder(me, old, '角色', '')['name'] == '角色')
kid = lib.add_folder(me, '冬装', old)['id']
check('分区里可以新建、改名、移动、删除文件夹', lib.edit_folder(me, kid, '冬天的衣服')['name'] == '冬天的衣服' and lib.edit_folder(me, kid, None, mine)['parent'] == mine
      and lib.delete_folder(me, kid)['folders'] == 1)
check('文件可以移进分区', lib.edit_asset(me, loose, folder=sys_of['成品/照片视频']['id'])['folder'] == sys_of['成品/照片视频']['id'])
check('自己建的同名「角色」放在别处没关系', lib.add_folder(me, '角色', mine)['name'] == '角色' and not [f for f in lib.folders(me) if f['parent'] == mine and f.get('sys')])

# ---- 成品默认进「成品」 ----
def job(mode):
    return dict(id='20261220-101010-abcdef', prompt='海边', params=dict(mode=mode, storyboard={'title': '饼干'}), tasks=[dict(name='Muse', status='done')])
a1 = lib.save_from_job(me, job('anime'), 0); a2 = lib.save_from_job(me, job(None), 0)
check('动画成品默认放进「成品/动画」', a1['folder'] == sys_of['成品/动画']['id'])
check('照片视频默认放进「成品/照片视频」', a2['folder'] == sys_of['成品/照片视频']['id'])
check('指定了文件夹就按指定的', lib.save_from_job(me, job('anime'), 0, folder=mine)['folder'] == mine)

# ---- 场景：画好的场景存进「场景」 ----
plate = tmp / 'plate.jpg'; plate.write_bytes(jpg('green'))
aj = dict(id='20261220-111111-aaaaaa', prompt='x', params=dict(mode='anime', storyboard={'locs': [{'id': 'L1', 'name': '客厅', 'desc': '有沙发的客厅'}]},
          plates={'L1': {'v': [{'local': str(tmp / 'nope.jpg')}, {'local': str(plate)}], 'pick': 1}}), tasks=[])
check('还没画好的场景不能存', raises(lambda: lib.save_plate(me, dict(aj, params=dict(aj['params'], plates={})), 'L1'), '还没画好'))
s = lib.handle_post(me, {'op': 'from_plate', 'job': aj['id'], 'loc': 'L1'}, find_job=lambda j: aj if j == aj['id'] else None)
check('存为场景：默认进「场景」、名字和说明来自分镜', s['folder'] == sys_of['场景']['id'] and s['name'] == '客厅' and s['note'] == '有沙发的客厅' and s['status'] == 'pending')
ml = MacLibrary(db, tmp, lambda u: b'', find_job=lambda w, j: aj if j == aj['id'] else None, log=lambda *a: None)
row = db.q('SELECT * FROM MyVideoAsset WHERE id=?', [s['id']])[0][0]
ml._op_plate(row, json.loads(row['todo']), row['todo'])
row = db.q('SELECT * FROM MyVideoAsset WHERE id=?', [s['id']])[0][0]
check('Mac 把「在用的那一版」复制进素材库', row['status'] == 'ready' and (tmp / f'{s["id"]}.jpg').read_bytes() == plate.read_bytes(), str(row['status']) + str(row['error']))
check('别人的任务存不了', raises(lambda: lib.handle_post(you, {'op': 'from_plate', 'job': 'zzz', 'loc': 'L1'}, find_job=lambda j: None), '找不到'))

# ---- 做动画时选场景 ----
sc = _anime.scenes(me)
check('「场景」里的图出现在动画页可选列表', [x['name'] for x in sc] == ['客厅'])
check('别人看不到我的场景', _anime.scenes(you) == [])
check('动画页的角色表里带场景', [x['name'] for x in _anime.cast_view(me, 'C')['scenes']] == ['客厅'])
check('选了不在「场景」里的图会被拒', raises(lambda: _anime.new_job({'story': '找饼干', 'scenes': [front]}, me, me), '不在素材库「场景」'))
j = _anime.new_job({'story': '找饼干', 'scenes': [s['id']]}, me, me)
ros = j['params']['roster']
check('选的场景记进任务，编号 S1', ros['scenes'] == [dict(id=s['id'], name='客厅', note='有沙发的客厅', loc='S1')], str(ros.get('scenes')))
sb = {'title': 't', 'cast': [], 'locs': [{'id': 'S1', 'name': '乱写的名字', 'desc': ''}, {'id': 'L1', 'name': '厨房', 'desc': '白色橱柜的厨房，窗在右边'}],
      'shots': [{'sec': 5, 'loc': 'S1', 'who': ['小明'], 'frame': '小明在客厅', 'action': '抬头'}, {'sec': 5, 'loc': 'L1', 'who': ['小明'], 'frame': '小明在厨房', 'action': '开柜子'}]}
c = _anime.clean(sb, ros)
s1 = next(x for x in c['locs'] if x['id'] == 'S1'); l1 = next(x for x in c['locs'] if x['id'] == 'L1')
check('分镜里用选好的场景：名字照素材库、描述用素材备注、记下素材编号', s1 == dict(id='S1', name='客厅', desc='有沙发的客厅', asset=s['id']), str(s1))
check('AI 另加的场景照常要画', 'asset' not in l1)
check('页面送回来的分镜改不了场景素材编号', 'asset' not in next(x for x in _anime.clean(dict(sb, locs=[dict(sb['locs'][1], asset=front)]), ros)['locs']))
db.q("UPDATE MyVideoJob SET status='planned', params=? WHERE id=?", [json.dumps(dict(j['params'], storyboard=c), ensure_ascii=False), j['id']])
check('按两个场景都要画来报价会被拦下（价格对不上）', raises(lambda: _anime.act(me, {'op': 'draw', 'id': j['id'], 'expect': _anime.draw_usd(2, 2)}, 30), '价格有变化'))
r = _anime.act(me, {'op': 'draw', 'id': j['id'], 'expect': _anime.draw_usd(2, 1)}, 30)
check('画图价格不算素材库场景（只画 1 个场景）', r['status'] == 'draw_queued')

# Mac 端：素材库场景直接当空镜头，不调画图接口
import animator
class Lib:
    def photo(self, aid, frame='first'): self.asked = aid; return plate.read_bytes()
an = animator.Anime(None, Lib(), 'http://x', 't', tmp / 'out', publish=lambda f: 'https://r2.test/' + Path(f).name,
                       post=lambda *a, **k: (_ for _ in ()).throw(AssertionError('不该调画图接口')), log=lambda *a: None)
f = dict(v=[], pick=0, status='todo')
an._lib_plate(dict(id=j['id'], params=r['params']), s1, f)
check('素材库场景直接用、不花钱', len(f['v']) == 1 and f['v'][0]['usd'] == 0 and Path(f['v'][0]['local']).is_file() and an.library.asked == s['id'], str(f))

# 文案与页面
for p, words in (('anime.html', ['id="scenes"', 'S.scenes:[]', '存为场景', 'l=>!l.asset', '存进素材库「成品/动画」', 'MyLib.savePlate']),
                 ('simple.html', ["pickPhotos('角色')", "pickPhotos('场景')", "p.mode==='anime'"]),
                 ('lib.js', ['SYS_ORDER', "start:", 'savePlate', "'成品/动画' : '成品/照片视频'"])):
    t = (ROOT / p).read_text(encoding='utf-8')
    check(f'{p} 接上了', all(w in t for w in words), str([w for w in words if w not in t]))

print('\n' + ('全部通过' if not fails else f'失败 {len(fails)}')); sys.exit(1 if fails else 0)
